import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import daily_backup


class DailyBackupTest(unittest.TestCase):
    def test_backup_failure_restarts_app_and_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            (root / "auto" / "deployed.json").write_text(json.dumps({"revision": "a" * 40}))
            with patch.object(daily_backup.deploy, "run", return_value="true") as run, \
                 patch.object(daily_backup.deploy, "wait_cuidado"), \
                 patch.object(daily_backup.deploy, "check_disk"), \
                 patch.object(daily_backup.deploy, "backup_cuidado", side_effect=RuntimeError("failed")):
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    daily_backup.backup(root)
            self.assertFalse((root / "auto" / "backup-pending.json").exists())
            self.assertTrue(any(call.args[:3] == ("docker", "start", "cuidado-coop-app-1")
                                for call in run.call_args_list))
            self.assertTrue(any(call.args[:3] == ("docker", "start", "cuidado-coop-nginx-1")
                                for call in run.call_args_list))

    def test_backup_does_not_stop_unhealthy_app(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            with patch.object(daily_backup.deploy, "run", return_value="false") as run:
                with self.assertRaisesRegex(RuntimeError, "stopped"):
                    daily_backup.backup(root)
            self.assertFalse((root / "auto" / "backup-pending.json").exists())
            self.assertFalse(any(call.args[:2] == ("docker", "stop") for call in run.call_args_list))


if __name__ == "__main__":
    unittest.main()
