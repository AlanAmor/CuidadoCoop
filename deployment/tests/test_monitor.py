import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor


class MonitorTest(unittest.TestCase):
    def test_smtp_cache_is_used_if_database_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            config = {"host": "smtp.example.org", "port": 587, "username": "sender",
                      "password": "secret", "from": "sender@example.org", "tls": 1, "ssl": 0}
            with patch.object(monitor, "command", return_value=json.dumps(config)):
                self.assertEqual(monitor.smtp_config(root), config)
            self.assertEqual((root / "auto" / "smtp-cache.json").stat().st_mode & 0o777, 0o600)
            with patch.object(monitor, "command", side_effect=subprocess.CalledProcessError(1, "docker")):
                self.assertEqual(monitor.smtp_config(root), config)
            with patch.object(monitor, "command", return_value=""):
                self.assertIsNone(monitor.smtp_config(root))
            self.assertFalse((root / "auto" / "smtp-cache.json").exists())

    def test_alert_is_sent_once_and_then_on_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            (root / "auto" / "monitor-config.json").write_text('{"recipient": "alerts@example.org"}')
            alerts = {"server": "Disk warning"}
            with patch.object(monitor, "collect", return_value=alerts) as collect, \
                 patch.object(monitor, "smtp_config", return_value={"host": "smtp"}) as config, \
                 patch.object(monitor, "send") as send:
                monitor.main(root)
                monitor.main(root)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(config.call_count, 2)
                collect.return_value = {}
                monitor.main(root)
                self.assertEqual(send.call_count, 2)

    def test_smtp_is_usable_when_cache_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            config = {"host": "smtp.example.org", "port": 587, "username": "sender",
                      "password": "secret", "from": "sender@example.org", "tls": 1, "ssl": 0}
            with patch.object(monitor, "command", return_value=json.dumps(config)), \
                 patch.object(monitor.deploy, "save_json", side_effect=OSError("disk full")):
                self.assertEqual(monitor.smtp_config(root), config)

    def test_storage_alerts_change_only_at_thresholds(self):
        alerts = {}
        monitor.usage_alert("server", 79, alerts)
        self.assertEqual(alerts, {})
        monitor.usage_alert("server", 80, alerts)
        warning = alerts["server"]
        monitor.usage_alert("server", 89, alerts)
        self.assertEqual(alerts["server"], warning)
        monitor.usage_alert("server", 90, alerts)
        self.assertNotEqual(alerts["server"], warning)

    def test_smtp_alert_authenticates_after_starttls(self):
        config = {"host": "smtp.example.org", "port": 587, "username": "sender",
                  "password": "secret", "from": "sender@example.org", "tls": 1, "ssl": 0}
        server = MagicMock()
        server.__enter__.return_value = server
        with patch.object(monitor.smtplib, "SMTP", return_value=server):
            monitor.send(config, "recipient@example.org", "Alert", "Disk warning")
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("sender", "secret")
        message = server.send_message.call_args.args[0]
        self.assertEqual(message["To"], "recipient@example.org")
        self.assertNotIn("secret", message.as_string())


if __name__ == "__main__":
    unittest.main()
