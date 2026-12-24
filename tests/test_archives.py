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
