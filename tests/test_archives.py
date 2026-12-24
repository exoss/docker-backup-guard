import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.archives import ArchiveStore


class TestArchiveStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "Backup_1.7z"
        self.file.write_bytes(b"abc")
        self.info = {"Size": 3, "Hashes": {"md5": hashlib.md5(b"abc").hexdigest()}}
        self.runner = Mock(side_effect=self.command)
        self.store = ArchiveStore(self.root, "remote:folder", self.runner, Mock())

    def command(self, args, **kwargs):
        if args[0] == "hashsum":
            self.assertEqual(args[1], "sha256")
            return Mock(returncode=0, stdout=hashlib.sha256(b"abc").hexdigest())
        return Mock(returncode=0, stdout=json.dumps(self.info))

    def test_hash_mismatch_keeps_pending_and_retries(self):
        self.info["Hashes"]["md5"] = "bad"
        self.assertFalse(self.store.publish(self.file, "full", False))
        self.assertTrue(self.file.exists())
        self.info["Hashes"].clear()
        self.assertEqual(self.store.retry(), [])
        self.assertFalse(self.file.exists())
        self.assertIn("hashsum", [c.args[0][0] for c in self.runner.call_args_list])

    def test_timeout_keeps_local(self):
        self.runner.side_effect = None
        self.runner.return_value = None
        self.assertFalse(self.store.publish(self.file, "full", False))
        self.assertTrue(self.file.exists())
        self.assertEqual(self.runner.call_args.kwargs["timeout"], 10800)

    @patch.dict(os.environ, RETENTION_DAYS="1", MIN_KEEP_BACKUPS="2")
    def test_retention_is_scoped(self):
        with patch("time.time", return_value=1):
            for i, kind in enumerate(["full", "portainer", "full", "full", "full"]):
                file = self.root / f"Backup_{i}.7z"
                file.write_bytes(b"abc")
                self.assertTrue(self.store.publish(file, kind, i == 2))
        with patch.dict(os.environ, RETENTION_DAYS="0"):
            self.store.prune("full")
            self.assertFalse(self.deletions())
        self.store.prune("full")
        self.assertEqual(self.deletions(), ["remote:folder/Backup_0.7z"])

    def deletions(self):
        return [c.args[0][1] for c in self.runner.call_args_list if c.args[0][0] == "deletefile"]

    def test_hashless_backend_must_verify_content(self):
        self.info["Hashes"].clear()
        self.runner.side_effect = lambda args, **kw: Mock(
            returncode=0, stdout="wrong" if args[0] == "hashsum" else json.dumps(self.info))
        self.assertFalse(self.store.publish(self.file, "full", False))
        self.assertTrue(self.file.exists())

    def test_bad_index_blocks_deletion(self):
        self.store.path.write_text("{")
        with self.assertRaises(ValueError):
            ArchiveStore(self.root, "remote:folder", self.runner, Mock())
        self.runner.assert_not_called()

    @patch.dict(os.environ, RETENTION_DAYS="1", MIN_KEEP_BACKUPS="1")
    def test_missing_protected_copy_blocks_pruning(self):
        with patch("time.time", return_value=1):
            self.store.publish(self.file, "full", False)
        self.file = self.root / "Backup_2.7z"
        self.file.write_bytes(b"abc")
        self.store.publish(self.file, "full", False)
        self.info["Size"] = 0
        with self.assertRaises(RuntimeError):
            self.store.prune("full")
        self.assertFalse(self.deletions())

    def test_interrupted_hash_keeps_verified_archive_queued(self):
        from app.snapshot import Job
        with Job(self.root) as job:
            stage = job.begin("full")
            file = stage / "Backup_new.7z"
            file.write_bytes(b"abc")
            with patch("app.archives.digests", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.store.publish(file, "full", False)
        with Job(self.root) as job:
            job.recover(Mock())
            store = ArchiveStore(self.root, self.store.target, self.runner, Mock())
            self.assertEqual(store.retry(), [])
            self.assertEqual(store.entries[file.name]["state"], "verified")
            self.assertFalse((self.root / file.name).exists())
