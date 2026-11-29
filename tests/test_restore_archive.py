import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from restore_archive import extract_backup, verify_checksum


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / "backup.tar.gz"
        self.stage = self.root / "stage"
        self.stage.mkdir()

    def write(self, entries):
        with tarfile.open(self.archive, "w:gz") as tf:
            for name, kind in entries:
                info = tarfile.TarInfo(name)
                info.type = kind
                if kind == tarfile.REGTYPE:
                    info.size = 1
                    tf.addfile(info, io.BytesIO(b"x"))
                else:
                    info.linkname = "/etc/passwd"
                    tf.addfile(info)

    def test_valid_archive(self):
        paths = [
            "etc/nault-push/backend.env", "etc/nault-push/vapid.pem",
            "etc/nault-push/storage.key", "etc/nault-push/release.token",
            "etc/systemd/system/nault-push.service",
            "opt/nault-web-push-backend/nault-push/requirements.txt",
            "opt/nault-web-push-backend/nault-push/backend/nault_push.py",
            "var/lib/nault-push/subscriptions.sqlite",
        ]
        self.write([(p, tarfile.REGTYPE) for p in paths])
        extract_backup(self.archive, self.stage, "nault-push")
        self.assertTrue(all((self.stage / p).is_file() for p in paths))

    def test_reject_unsafe_members(self):
        for path, kind in [
            ("/etc/passwd", tarfile.REGTYPE),
            ("etc/nault-push/../../passwd", tarfile.REGTYPE),
            ("etc/nault-push-test/vapid.pem", tarfile.REGTYPE),
            ("etc/nault-push/vapid.pem", tarfile.SYMTYPE),
            ("etc/nault-push/storage.key", tarfile.LNKTYPE),
        ]:
            with self.subTest(path=path, kind=kind):
                self.write([(path, kind)])
                with self.assertRaises(ValueError):
                    extract_backup(self.archive, self.stage, "nault-push")

    def test_reject_incomplete_archive(self):
        self.write([])
        with self.assertRaises(ValueError):
            extract_backup(self.archive, self.stage, "nault-push")

    def test_checksum(self):
        self.write([])
        checksum = Path(str(self.archive) + ".sha256")
        checksum.write_text(hashlib.sha256(self.archive.read_bytes()).hexdigest() + "  backup.tar.gz\n")
        verify_checksum(self.archive)
        checksum.write_text("0" * 64 + "  backup.tar.gz\n")
        with self.assertRaises(ValueError):
            verify_checksum(self.archive)
