import gzip
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_deploy as deploy


class AutoDeployTest(unittest.TestCase):
    def test_only_latest_successful_push_ci_allows_deployment(self):
        revision = "a" * 40
        runs = [
            {"head_sha": revision, "created_at": "2026-01-01", "id": 1,
             "status": "completed", "conclusion": "success"},
            {"head_sha": revision, "created_at": "2026-01-02", "id": 2,
             "status": "completed", "conclusion": "failure"},
        ]
        with patch.object(deploy.urllib.request, "urlopen",
                          return_value=io.BytesIO(json.dumps({"workflow_runs": runs}).encode())):
            self.assertFalse(deploy.ci_passed("CuidadoCoop", revision))
        runs[1]["conclusion"] = "success"
        with patch.object(deploy.urllib.request, "urlopen",
                          return_value=io.BytesIO(json.dumps({"workflow_runs": runs}).encode())):
            self.assertTrue(deploy.ci_passed("CuidadoCoop", revision))

    def test_failed_backup_never_starts_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            with patch.object(deploy, "check_disk"), \
                 patch.object(deploy, "run", return_value="sha256:previous"), \
                 patch.object(deploy, "backup_cuidado", side_effect=RuntimeError("disk")), \
                 patch.object(deploy, "compose") as compose, \
                 patch.object(deploy, "recover_cuidado") as recover:
                with self.assertRaisesRegex(RuntimeError, "disk"):
                    deploy.deploy_cuidado(root, "b" * 40, root / "release", "a" * 40)
            self.assertFalse(compose.called)
            recover.assert_called_once()
            state = json.loads((root / "auto" / "pending.json").read_text())
            self.assertEqual(state["phase"], "preparing")

    def test_failed_candidate_keeps_restore_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            backup = root / "backup"
            with patch.object(deploy, "check_disk"), \
                 patch.object(deploy, "run", return_value="sha256:previous"), \
                 patch.object(deploy, "backup_cuidado", return_value=backup), \
                 patch.object(deploy, "compose"), \
                 patch.object(deploy, "wait_cuidado", side_effect=RuntimeError("startup")), \
                 patch.object(deploy, "recover_cuidado") as recover:
                with self.assertRaisesRegex(RuntimeError, "startup"):
                    deploy.deploy_cuidado(root, "b" * 40, root / "release", "a" * 40)
            recover.assert_called_once()
            state = json.loads((root / "auto" / "pending.json").read_text())
            self.assertEqual(state["phase"], "restore")
            self.assertEqual(state["backup"], str(backup))

    def test_database_restore_streams_decompressed_sql(self):
        class Capture(io.BytesIO):
            def close(self):
                self.saved = self.getvalue()
                super().close()

        class Importer:
            def __init__(self):
                self.stdin = Capture()

            def wait(self):
                return 0

        importer = Importer()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "database.sql.gz"
            with gzip.open(path, "wb") as file:
                file.write(b"CREATE TABLE test (id INT);\n")
            with patch.object(deploy.subprocess, "Popen", return_value=importer):
                deploy.import_database(path)
        self.assertEqual(importer.stdin.saved, b"CREATE TABLE test (id INT);\n")

    def test_backup_index_preserves_names_and_ids(self):
        rows = '\n'.join([
            json.dumps(["socios", 1, "María Pérez"], ensure_ascii=False),
            json.dumps(["clientes", 1, "María Pérez"], ensure_ascii=False),
        ])
        with patch.object(deploy, "run", return_value=rows):
            index = deploy.backup_legajo_index()
        self.assertEqual(index, {"socios": {"1": "María Pérez"},
                                 "clientes": {"1": "María Pérez"}})

    def test_interrupted_revision_is_recovered_and_not_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auto = root / "auto"
            auto.mkdir()
            old_revision, failed_revision = "a" * 40, "b" * 40
            deploy.save_json(auto / "deployed.json", {"revision": old_revision})
            deploy.save_json(auto / "pending.json", {"candidate_revision": failed_revision})

            def recover(_root, pending):
                deploy.clear_pending(pending)

            with patch.dict(deploy.PROJECTS, {"cuidado": (root, "CuidadoCoop")}), \
                 patch.object(deploy, "recover_cuidado", side_effect=recover) as recovery, \
                 patch.object(deploy, "compose"), \
                 patch.object(deploy, "fetch_revision", return_value=(root, failed_revision)), \
                 patch.object(deploy, "deploy_cuidado") as deployment:
                deploy.main("cuidado")
            recovery.assert_called_once()
            deployment.assert_not_called()
            self.assertEqual(json.loads((auto / "blocked.json").read_text())["revision"],
                             failed_revision)

    def test_azul_release_is_readable_by_nginx(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "auto").mkdir()
            release = root / "release"
            release.mkdir(mode=0o700)
            with patch.object(deploy, "compose"), patch.object(deploy, "wait_azul"):
                deploy.deploy_azul(root, "b" * 40, release, {"revision": "a" * 40})
            self.assertEqual(release.stat().st_mode & 0o777, 0o755)


if __name__ == "__main__":
    unittest.main()
