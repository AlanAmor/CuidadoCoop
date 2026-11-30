import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup_export


class BackupExportTest(unittest.TestCase):
    def test_completed_backup_is_exported_with_checksums(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = "20261130T210000Z-" + "a" * 40
            backup = root / "backups" / name
            backup.mkdir(parents=True)
            (backup / "database.sql.gz").write_bytes(b"database")
            (backup / "metadata.json").write_text("{}")
            (backup / "legajos-index.json").write_text('{"socios": {}, "clientes": {}}')
            with tarfile.open(backup / "legajos.tar.gz", "w:gz") as archive:
                info = tarfile.TarInfo("socios/1/archivo.pdf")
                info.size = 4
                archive.addfile(info, io.BytesIO(b"data"))
            output = io.BytesIO()
            backup_export.export(root, name, output)
            output.seek(0)
            with tarfile.open(fileobj=output) as archive:
                self.assertEqual(archive.extractfile("database.sql.gz").read(), b"database")
                self.assertIn("database.sql.gz", json.load(archive.extractfile("checksums.json")))

    def test_rejects_traversal_and_links(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legajos.tar.gz"
            for name, kind in (("../outside", tarfile.REGTYPE), ("socios/1/link", tarfile.SYMTYPE)):
                with tarfile.open(path, "w:gz") as archive:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    archive.addfile(info)
                with self.assertRaises(ValueError):
                    backup_export.validate_archive(path)


if __name__ == "__main__":
    unittest.main()
