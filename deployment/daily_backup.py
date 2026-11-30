#!/usr/bin/env python3
"""Create a consistent backup while coordinating with the deployment agent."""

import fcntl
import json
import logging
from pathlib import Path
import sys

import auto_deploy as deploy

ROOT = Path("/srv/cuidado-coop")
LOG = logging.getLogger("daily-backup")


def backup(root):
    auto = root / "auto"
    with (auto / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        deploy.recover_scheduled_backup(root)
        if (auto / "pending.json").exists():
            raise RuntimeError("Deployment recovery is pending")
        for container in ("cuidado-coop-app-1", "cuidado-coop-nginx-1"):
            status = deploy.run("docker", "inspect", "-f", "{{.State.Running}}", container, capture=True)
            if status != "true":
                raise RuntimeError(f"Cannot back up while {container} is stopped")
        deploy.check_disk(root)
        revision = json.loads((auto / "deployed.json").read_text(encoding="utf-8"))["revision"]
        if not deploy.SHA.fullmatch(revision):
            raise ValueError("Invalid deployed revision")
        marker = auto / "backup-pending.json"
        deploy.save_json(marker, {"revision": revision})
        try:
            deploy.run("docker", "stop", "-t", "20", "cuidado-coop-nginx-1")
            deploy.run("docker", "stop", "-t", "20", "cuidado-coop-app-1")
            saved = deploy.backup_cuidado(root, revision)
        finally:
            deploy.recover_scheduled_backup(root)
        deploy.prune_backups(root, saved)
        LOG.info("Daily backup completed: %s", saved.name)


def recover_locked(root):
    with (root / "auto" / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        deploy.recover_scheduled_backup(root)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if len(sys.argv) != 2 or sys.argv[1] not in ("backup", "recover"):
        raise SystemExit("Usage: daily_backup.py backup|recover")
    try:
        (backup if sys.argv[1] == "backup" else recover_locked)(ROOT)
    except Exception:
        LOG.exception("Daily backup operation failed")
        raise SystemExit(1)
