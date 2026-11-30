#!/usr/bin/env python3
"""Deploy CI-approved main revisions; credentials stay on the server."""

import datetime as dt
import fcntl
import gzip
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PROJECTS = {
    "cuidado": (Path("/srv/cuidado-coop"), "CuidadoCoop"),
    "azul": (Path("/srv/azul-web"), "AzulWeb"),
}
LOG = logging.getLogger("auto-deploy")
SHA = re.compile(r"^[0-9a-f]{40}$")
BACKUP_NAME = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{40}$")


def run(*args, capture=False, timeout=600, input_file=None, output_file=None):
    result = subprocess.run(
        list(map(str, args)), check=True, timeout=timeout, stdin=input_file,
        stdout=subprocess.PIPE if capture else output_file,
        text=capture,
    )
    return result.stdout.strip() if capture else None


def save_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def clear_pending(path):
    path.unlink()
    sync_directory(path.parent)


def recover_scheduled_backup(root):
    marker = root / "auto" / "backup-pending.json"
    if not marker.exists():
        return
    LOG.warning("Restarting CuidadoCoop after an interrupted backup")
    run("docker", "start", "cuidado-coop-app-1")
    wait_cuidado()
    run("docker", "start", "cuidado-coop-nginx-1")
    clear_pending(marker)


def compose(root, override, *arguments):
    command = ["docker", "compose", "--project-directory", root, "-f", root / "compose.yaml"]
    if override is not None:
        command.extend(["-f", override])
    run(*command, *arguments)


def write_override(path, service, image=None, source=None):
    if image is not None:
        content = {"services": {service: {"image": image}}}
    else:
        content = {"services": {service: {"volumes": [
            f"{source}:/usr/share/nginx/html:ro"
        ]}}}
    save_json(path, content)


def fetch_revision(root, repository):
    git_dir = root / "auto" / "repo.git"
    if not git_dir.exists():
        run("git", "init", "--bare", git_dir)
        run("git", "--git-dir", git_dir, "remote", "add", "origin",
            f"https://github.com/AlanAmor/{repository}.git")
    run("git", "--git-dir", git_dir, "fetch", "--quiet", "--no-tags",
        "origin", "+refs/heads/main:refs/heads/main")
    revision = run("git", "--git-dir", git_dir, "rev-parse", "refs/heads/main", capture=True)
    if not SHA.fullmatch(revision):
        raise ValueError("Invalid Git revision")
    return git_dir, revision


def ci_passed(repository, revision):
    url = (f"https://api.github.com/repos/AlanAmor/{repository}/actions/workflows/ci.yml/runs"
           f"?branch=main&event=push&head_sha={revision}&per_page=10")
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "cuidado-deploy",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        data = json.load(response)
    runs = [item for item in data["workflow_runs"] if item["head_sha"] == revision]
    if not runs:
        LOG.info("No push CI run for %s yet", revision)
        return False
    latest = max(runs, key=lambda item: (item["created_at"], item["id"]))
    if latest["status"] != "completed" or latest["conclusion"] != "success":
        LOG.warning("CI for %s is %s/%s", revision, latest["status"], latest["conclusion"])
        return False
    return True


def checkout_release(root, git_dir, revision):
    releases = root / "releases"
    releases.mkdir(mode=0o700, exist_ok=True)
    release = releases / revision
    if release.exists():
        current = run("git", "-C", release, "rev-parse", "HEAD", capture=True)
        if current != revision or run("git", "-C", release, "status", "--porcelain", capture=True):
            raise RuntimeError(f"Existing release is not clean: {release}")
        return release
    temporary = Path(tempfile.mkdtemp(prefix=".release-", dir=releases))
    try:
        run("git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", git_dir, temporary)
        run("git", "-C", temporary, "checkout", "--quiet", "--detach", revision)
        os.rename(temporary, release)
        sync_directory(releases)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return release


def check_disk(root):
    available = shutil.disk_usage(root).free
    sizes = run("du", "-sk", "/var/lib/docker/volumes/cuidado-coop_db-data/_data",
                root / "legajos", capture=True)
    data_bytes = sum(int(line.split()[0]) * 1024 for line in sizes.splitlines())
    required = max(5 * 1024**3, 2 * data_bytes + 1024**3)
    if available < required:
        raise RuntimeError(f"Insufficient disk space: {available} bytes free, {required} required")


def backup_legajo_index():
    query = (
        "SELECT JSON_ARRAY('socios', id, CONCAT_WS(' ', nombre, apellido)) FROM socios "
        "UNION ALL SELECT JSON_ARRAY('clientes', id, nombre_paciente) FROM clientes"
    )
    rows = run(
        "docker", "exec", "cuidado-coop-db-1", "sh", "-c",
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -u root --default-character-set=utf8mb4 '
        '--batch --raw --skip-column-names cooperativa_db -e "$1"',
        "sh", query, capture=True,
    )
    index = {"socios": {}, "clientes": {}}
    for line in rows.splitlines():
        kind, identifier, name = json.loads(line)
        if kind not in index or not isinstance(identifier, int) or not isinstance(name, str):
            raise ValueError("Invalid legajo owner in database")
        index[kind][str(identifier)] = name
    return index


def backup_cuidado(root, revision):
    backups = root / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    name = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + revision
    backup = backups / name
    backup.mkdir(mode=0o700)
    db_file = backup / "database.sql.gz"
    with db_file.open("wb") as target:
        proc = subprocess.Popen([
            "docker", "exec", "cuidado-coop-db-1", "sh", "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump -u root '
            '--single-transaction --routines --triggers --events '
            '--set-gtid-purged=OFF --no-tablespaces cooperativa_db',
        ], stdout=subprocess.PIPE)
        try:
            with gzip.GzipFile(fileobj=target, mode="wb") as compressed:
                shutil.copyfileobj(proc.stdout, compressed)
        except Exception:
            proc.terminate()
            proc.wait()
            raise
        finally:
            proc.stdout.close()
        if proc.wait() != 0:
            raise RuntimeError("Database backup failed")
        target.flush()
        os.fsync(target.fileno())
    save_json(backup / "legajos-index.json", backup_legajo_index())
    archive = backup / "legajos.tar.gz"
    run("tar", "--numeric-owner", "-C", root / "legajos", "-czf", archive, ".")
    run("gzip", "-t", db_file)
    run("tar", "-tzf", archive, output_file=subprocess.DEVNULL)
    with archive.open("rb") as file:
        os.fsync(file.fileno())
    save_json(backup / "metadata.json", {"revision": revision})
    sync_directory(backups)
    return backup


def prune_backups(root, current):
    cutoff = time.time() - 7 * 86400
    for path in (root / "backups").iterdir():
        if (path == current or path.is_symlink() or not path.is_dir()
                or not BACKUP_NAME.fullmatch(path.name)
                or not (path / "metadata.json").is_file()
                or path.stat().st_mtime >= cutoff):
            continue
        LOG.info("Removing expired local backup %s", path.name)
        shutil.rmtree(path)


def wait_cuidado(timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run([
            "docker", "exec", "cuidado-coop-app-1", "curl", "-fsS",
            "--max-time", "3", "http://127.0.0.1:8080/login",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            time.sleep(5)
            run("docker", "exec", "cuidado-coop-app-1", "curl", "-fsS",
                "--max-time", "3", "http://127.0.0.1:8080/login",
                output_file=subprocess.DEVNULL)
            return
        time.sleep(3)
    raise RuntimeError("CuidadoCoop did not become ready")


def import_database(db_file):
    importer = subprocess.Popen([
        "docker", "exec", "-i", "cuidado-coop-db-1", "sh", "-c",
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -u root cooperativa_db',
    ], stdin=subprocess.PIPE)
    try:
        with gzip.open(db_file, "rb") as source:
            shutil.copyfileobj(source, importer.stdin)
    finally:
        importer.stdin.close()
        returncode = importer.wait()
    if returncode != 0:
        raise RuntimeError("Database restoration failed")


def restore_cuidado(root, backup):
    run("docker", "stop", "-t", "20", "cuidado-coop-nginx-1")
    run("docker", "stop", "-t", "20", "cuidado-coop-app-1")
    db_file = backup / "database.sql.gz"
    archive = backup / "legajos.tar.gz"
    run("gzip", "-t", db_file)
    run("tar", "-tzf", archive, output_file=subprocess.DEVNULL)
    run("docker", "exec", "cuidado-coop-db-1", "sh", "-c",
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -u root -e '
        '"DROP DATABASE IF EXISTS cooperativa_db; '
        'CREATE DATABASE cooperativa_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"')
    import_database(db_file)
    restored = Path(tempfile.mkdtemp(prefix=".restore-", dir=root))
    try:
        run("tar", "--numeric-owner", "--same-owner", "-C", restored, "-xzf", archive)
        os.chown(restored, 10001, 10001)
        os.chmod(restored, 0o700)
        legajos = root / "legajos"
        if legajos.is_symlink():
            raise RuntimeError("Legajos directory must not be a symlink")
        if legajos.exists():
            displaced = Path(tempfile.mkdtemp(prefix="displaced-", dir=backup))
            displaced.rmdir()
            os.rename(legajos, displaced)
        os.rename(restored, legajos)
        sync_directory(root)
    finally:
        if restored.exists():
            shutil.rmtree(restored)


def recover_cuidado(root, pending):
    state = json.loads(pending.read_text(encoding="utf-8"))
    rollback = root / "auto" / "rollback.json"
    write_override(rollback, "app", image=state["old_image"])
    if state["phase"] == "restore":
        LOG.warning("Restoring CuidadoCoop backup after interrupted or failed deployment")
        restore_cuidado(root, Path(state["backup"]))
    else:
        run("docker", "stop", "-t", "20", "cuidado-coop-nginx-1")
        run("docker", "stop", "-t", "20", "cuidado-coop-app-1")
    compose(root, rollback, "up", "-d", "--no-deps", "--no-build", "--force-recreate", "app")
    wait_cuidado()
    write_override(root / "auto" / "active.json", "app", image=state["old_image"])
    save_json(root / "auto" / "deployed.json", {"revision": state["old_revision"]})
    clear_pending(pending)
    compose(root, None, "start", "nginx")
    LOG.warning("Previous CuidadoCoop version restored")


def deploy_cuidado(root, revision, release, old_revision):
    check_disk(root)
    image = f"cuidado-coop-app:rev-{revision}"
    run("docker", "build", "--quiet", "-t", image, release, timeout=1800)
    check_disk(root)
    old_image = run("docker", "inspect", "-f", "{{.Image}}", "cuidado-coop-app-1", capture=True)
    rollback_tag = f"cuidado-coop-app:rollback-{revision}"
    run("docker", "tag", old_image, rollback_tag)
    pending = root / "auto" / "pending.json"
    state = {"phase": "preparing", "old_image": rollback_tag, "old_revision": old_revision,
             "candidate_revision": revision}
    save_json(pending, state)
    try:
        run("docker", "stop", "-t", "20", "cuidado-coop-nginx-1")
        run("docker", "stop", "-t", "20", "cuidado-coop-app-1")
        backup = backup_cuidado(root, revision)
        state.update(phase="restore", backup=str(backup))
        save_json(pending, state)
        candidate = root / "auto" / "candidate.json"
        write_override(candidate, "app", image=image)
        compose(root, candidate, "up", "-d", "--no-deps", "--no-build", "--force-recreate", "app")
        wait_cuidado()
        write_override(root / "auto" / "active.json", "app", image=image)
        save_json(root / "auto" / "deployed.json", {"revision": revision})
        clear_pending(pending)
    except Exception:
        LOG.exception("CuidadoCoop deployment failed; attempting recovery")
        recover_cuidado(root, pending)
        raise
    compose(root, None, "start", "nginx")
    prune_backups(root, backup)
    LOG.info("CuidadoCoop deployed: %s", revision)


def wait_azul(timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:18081/", timeout=3) as response:
                if response.status == 200 and b"<html" in response.read(4096).lower():
                    return
        except OSError:
            time.sleep(2)
    raise RuntimeError("AzulWeb did not become ready")


def recover_azul(root, pending):
    state = json.loads(pending.read_text(encoding="utf-8"))
    rollback = root / "auto" / "rollback.json"
    write_override(rollback, "nginx", source=state["old_source"])
    compose(root, rollback, "up", "-d", "--no-deps", "--force-recreate", "nginx")
    wait_azul()
    write_override(root / "auto" / "active.json", "nginx", source=state["old_source"])
    save_json(root / "auto" / "deployed.json", {
        "revision": state["old_revision"], "source": state["old_source"]
    })
    clear_pending(pending)
    LOG.warning("Previous AzulWeb version restored")


def deploy_azul(root, revision, release, old):
    os.chmod(release, 0o755)
    pending = root / "auto" / "pending.json"
    save_json(pending, {"candidate_revision": revision, "old_revision": old["revision"],
                        "old_source": old.get("source", str(root / "source"))})
    try:
        candidate = root / "auto" / "candidate.json"
        write_override(candidate, "nginx", source=release)
        compose(root, candidate, "up", "-d", "--no-deps", "--force-recreate", "nginx")
        wait_azul()
        write_override(root / "auto" / "active.json", "nginx", source=release)
        save_json(root / "auto" / "deployed.json", {"revision": revision, "source": str(release)})
        clear_pending(pending)
    except Exception:
        LOG.exception("AzulWeb deployment failed; attempting recovery")
        recover_azul(root, pending)
        raise
    LOG.info("AzulWeb deployed: %s", revision)


def main(project):
    root, repository = PROJECTS[project]
    auto = root / "auto"
    auto.mkdir(mode=0o700, exist_ok=True)
    with (auto / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.info("Deployment already running for %s", project)
            return
        if project == "cuidado":
            recover_scheduled_backup(root)
        pending = auto / "pending.json"
        if pending.exists():
            interrupted = json.loads(pending.read_text(encoding="utf-8"))
            save_json(auto / "blocked.json", {"revision": interrupted["candidate_revision"]})
            (recover_cuidado if project == "cuidado" else recover_azul)(root, pending)
        deployed = json.loads((auto / "deployed.json").read_text(encoding="utf-8"))
        if project == "cuidado":
            compose(root, None, "start", "nginx")
            if (root / "backups").exists():
                prune_backups(root, None)
        git_dir, revision = fetch_revision(root, repository)
        if revision == deployed["revision"]:
            return
        blocked = auto / "blocked.json"
        if blocked.exists() and json.loads(blocked.read_text(encoding="utf-8"))["revision"] == revision:
            LOG.error("Revision %s is blocked after a failed deployment", revision)
            return
        run("git", "--git-dir", git_dir, "merge-base", "--is-ancestor",
            deployed["revision"], revision)
        if not ci_passed(repository, revision):
            return
        release = checkout_release(root, git_dir, revision)
        try:
            if project == "cuidado":
                deploy_cuidado(root, revision, release, deployed["revision"])
            else:
                deploy_azul(root, revision, release, deployed)
        except Exception:
            current = json.loads((auto / "deployed.json").read_text(encoding="utf-8"))
            if current["revision"] != revision:
                save_json(blocked, {"revision": revision})
            raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if len(sys.argv) != 2 or sys.argv[1] not in PROJECTS:
        raise SystemExit("Usage: auto_deploy.py cuidado|azul")
    try:
        main(sys.argv[1])
    except Exception:
        LOG.exception("Automatic deployment failed")
        raise SystemExit(1)
