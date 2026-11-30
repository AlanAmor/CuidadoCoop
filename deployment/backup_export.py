#!/usr/bin/env python3
"""Export completed backups to the trusted Windows machine over SSH."""

import fcntl
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import sys
import tarfile
import time

import auto_deploy as deploy

ROOT = Path("/srv/cuidado-coop")


def validate_archive(path):
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            parts = PurePosixPath(member.name).parts
            if not parts:
                continue
            if (member.name.startswith("/") or ".." in parts or
                    not (member.isdir() or member.isfile())):
                raise ValueError("Unsafe member in legajos archive")
            if parts[0] not in ("socios", "clientes"):
                raise ValueError("Unexpected legajo archive directory")
            if len(parts) > 3 or (len(parts) >= 2 and not parts[1].isdigit()):
                raise ValueError("Unexpected legajo archive path")
            if member.isfile() and len(parts) != 3:
                raise ValueError("Unexpected legajo file path")


def completed(root):
    backups = root / "backups"
    if not backups.exists():
        return []
    return sorted(
        p.name for p in backups.iterdir()
        if deploy.BACKUP_NAME.fullmatch(p.name) and not p.is_symlink() and p.is_dir()
        and all((p / name).is_file() and not (p / name).is_symlink()
                for name in ("database.sql.gz", "legajos.tar.gz", "metadata.json",
                             "legajos-index.json"))
    )


def add_bytes(archive, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o600
    archive.addfile(info, io.BytesIO(data))


def export(root, name, output):
    if not deploy.BACKUP_NAME.fullmatch(name) or name not in completed(root):
        raise ValueError("Unknown or incomplete backup")
    backup = root / "backups" / name
    validate_archive(backup / "legajos.tar.gz")
    names = ("database.sql.gz", "legajos.tar.gz", "metadata.json", "legajos-index.json")
    checksums = {}
    for filename in names:
        with (backup / filename).open("rb") as file:
            digest = hashlib.sha256()
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
            checksums[filename] = digest.hexdigest()
    with tarfile.open(fileobj=output, mode="w|") as archive:
        for filename in names:
            archive.add(backup / filename, arcname=filename, recursive=False)
        add_bytes(archive, "checksums.json", json.dumps(checksums).encode("utf-8"))


def main(args):
    with (ROOT / "auto" / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args == ["list"]:
            print(json.dumps(completed(ROOT)))
        elif len(args) == 2 and args[0] == "export":
            export(ROOT, args[1], sys.stdout.buffer)
        elif (len(args) == 3 and args[0] == "ack" and args[1] in completed(ROOT)
              and args[2].isdigit() and 0 <= int(args[2]) <= 100):
            deploy.save_json(ROOT / "auto" / "last-copy.json",
                             {"backup": args[1], "completed_at": time.time(),
                              "disk_percent": int(args[2])})
            failed = ROOT / "auto" / "copy-failed.json"
            if failed.exists():
                deploy.clear_pending(failed)
        elif args == ["sync-failed"]:
            deploy.save_json(ROOT / "auto" / "copy-failed.json", {"time": time.time()})
        else:
            raise ValueError("Invalid backup export operation")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as exc:
        print(f"Backup export failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
