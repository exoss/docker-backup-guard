import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

for module in ("docker", "dotenv", "requests", "urllib3", "schedule", "streamlit"):
    sys.modules.setdefault(module, Mock())

from app.engine import BackupEngine
from app.snapshot import Job


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.output = self.root / "backups"
        self.output.mkdir()
        self.password = secrets.token_hex()
        env = patch.dict(os.environ, BACKUP_PASSWORD=self.password, MIN_FREE_MB="0")
        env.start()
        self.addCleanup(env.stop)
        api = patch("app.engine.APIHandler")
        self.api = api.start().return_value
        self.addCleanup(api.stop)
        self.engine = engine = BackupEngine.__new__(BackupEngine)
        engine.backup_root = str(self.output)
        engine._log = Mock()
        engine._send_healthcheck = Mock()
        engine.portainer_api_configured = False
        engine._get_rclone_target_path = Mock(return_value="remote:backups")
        engine._run_rclone = Mock(return_value=None)
        self.c = Mock(id="abc", status="running", labels={"backup.enable": "true"})
        self.c.name = "example"
        self.c.attrs = {"Config": {"Image": "test"}}
        engine.client = Mock()
        engine.client.containers.get.return_value = self.c
        engine.get_backup_candidates = Mock(return_value=[self.c])
        engine.get_container_volumes = Mock(return_value=[str(self.source)])

    def state(self):
        return json.loads((self.output / "backup_state.json").read_text())

    def failure(self):
        self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "failed")
        self.engine._send_healthcheck.assert_called_with("failure")
        self.assertGreaterEqual(self.api.send_gotify_notification.call_args.kwargs["priority"], 8)
        self.assertFalse(list(self.output.glob("temp_*")))

    def test_bad_key(self):
        with patch.dict(os.environ, BACKUP_PASSWORD="ENC(invalid)"), patch("app.security._get_key", side_effect=ValueError):
            self.failure()
        self.c.stop.assert_not_called()

    def test_insufficient_space(self):
        with patch("app.snapshot.shutil.disk_usage", return_value=Mock(free=0)):
            self.failure()
        self.c.stop.assert_not_called()

    def test_empty(self):
        self.engine.get_backup_candidates.return_value = []
        self.failure()

    def test_busy(self):
        with Job(self.output):
            self.assertFalse(self.engine.perform_backup())
            self.c.stop.assert_not_called()
            self.api.send_gotify_notification.assert_called_once()

    @unittest.skipUnless(shutil.which("7z"), "requires 7z")
    def test_upload_timeout_and_restore(self):
        file = self.source / "config"
        file.write_bytes(os.urandom(300))
        file.chmod(0o640)
        os.link(file, self.source / "hard")
        (self.source / "link").symlink_to("config")
        self.failure()
        archive, = self.output.glob("*.7z")
        subprocess.run(["7z", "x", str(archive)], input=self.password + "\n",
                       text=True, capture_output=True, check=True, cwd=self.root)
        subprocess.run(["tar", "-xf", "hostfs.tar"], check=True, cwd=self.root)
        tree = self.root / "hostfs" / str(self.source).lstrip("/")
        restored = tree / "config"
        self.assertEqual(sorted(os.listdir(tree)), sorted(os.listdir(self.source)))
        self.assertEqual(restored.read_bytes(), file.read_bytes())
        self.assertEqual(os.readlink(tree / "link"), "config")
        self.assertTrue(restored.samefile(tree / "hard"))
        for attr in ("st_mode", "st_uid", "st_gid", "st_mtime_ns"):
            self.assertEqual(getattr(file.stat(), attr), getattr(restored.stat(), attr))

    @patch("app.engine.ArchiveStore")
    def test_partial(self, store):
        good = self.root / "good"
        good.write_text("test")
        self.engine.get_container_volumes.return_value += [str(good)]
        def copy(src, tree, timeout):
            if src == str(good):
                raise OSError
            (tree / "data").mkdir()
        with patch("app.engine.copy_path", side_effect=copy), patch.object(self.engine, "_pack", return_value=good):
            self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "partial")
        store.return_value.prune.assert_not_called()
        store.return_value.publish.assert_called_once_with(good, "full", True)
        self.c.start.assert_called_once()

    def test_startup_recovers_old_staging_only(self):
        old = self.output / "temp_20250101_031122"
        old.mkdir()
        other = self.output / "temp_custom"
        other.mkdir()
        self.engine.recover_interrupted()
        self.assertFalse(old.exists())
        self.assertTrue(other.exists())
        self.api.send_gotify_notification.assert_called_once()

    @patch("app.engine.ArchiveStore")
    def test_full_success_is_separate_from_single(self, store):
        store.return_value.retry.return_value = []
        self.c.status = "exited"
        with patch.object(self.engine, "_pack", return_value=self.source):
            self.assertTrue(self.engine.perform_backup())
            self.engine._send_healthcheck.assert_called_with("success")
            full = self.state()
            self.assertTrue(self.engine.perform_backup("abc"))
            data = self.state()
            self.assertEqual(data.pop("scopes")["Container_abc"]["last_status"], "success")
            self.assertEqual(data, full)
        self.c.start.assert_not_called()
        self.c.stop.assert_not_called()

    @patch("app.engine.ArchiveStore")
    def test_restart_failure_retains_journal(self, store):
        store.return_value.retry.return_value = []
        self.c.start.side_effect = OSError
        with patch("time.sleep"), patch.object(self.engine, "_pack", return_value=self.source):
            self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "partial")
        self.assertTrue((self.output / "active_job.json").exists())
        self.assertGreaterEqual(self.api.send_gotify_notification.call_count, 2)
        store.return_value.prune.assert_not_called()

    @patch("app.engine.ArchiveStore")
    def test_portainer_failure_blocks_full_success(self, store):
        store.return_value.retry.return_value = []
        self.engine.portainer_api_configured = True
        self.api.download_portainer_backup.return_value = None
        with patch.object(self.engine, "_pack", return_value=self.source):
            self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "partial")
        self.assertEqual(self.state()["scopes"]["portainer"]["last_status"], "failed")
        self.engine._send_healthcheck.assert_called_with("failure")
        store.return_value.prune.assert_not_called()

    def test_compression_exception(self):
        with patch.object(self.engine, "_pack", side_effect=OSError):
            self.failure()
        self.c.start.assert_called_once()

    def test_missing_password(self):
        with patch.dict(os.environ, BACKUP_PASSWORD=""):
            self.failure()
        self.c.stop.assert_not_called()
