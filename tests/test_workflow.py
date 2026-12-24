import json
import os
import secrets
import socket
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

    @patch("app.engine.ArchiveStore")
    def test_external_link_keeps_other_files_in_partial_archive(self, store):
        store.return_value.retry.return_value = []
        store.return_value.publish.side_effect = lambda path, *_: path.rename(self.output / path.name)
        link = self.source / "localtime"
        link.symlink_to("/usr/share/zoneinfo/Europe/Berlin")
        (self.source / "document").write_text("kept")
        self.assertFalse(self.engine.perform_backup())
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.state()["last_status"], "partial")
        self.assertIn("localtime", self.state()["issues"][0])
        store.return_value.prune.assert_not_called()
        original, _, partial = store.return_value.publish.call_args.args
        archive = self.output / original.name
        self.assertTrue(partial)
        self.assertTrue(archive.name.startswith("Partial_"))
        from app.recovery import Recovery
        result = Recovery(self.engine).prepare(archive.name, False, self.password)
        meta = json.loads((result / "restore_map.json").read_text())
        self.assertEqual(meta["capture"], "partial")
        folder = result / "hostfs" / str(self.source).lstrip("/")
        self.assertFalse(os.path.lexists(folder / "localtime"))
        self.assertEqual((folder / "document").read_text(), "kept")

    @patch("app.engine.ArchiveStore")
    def test_empty_container_does_not_make_other_backups_partial(self, store):
        store.return_value.retry.return_value = []
        empty = Mock(id="empty", attrs={"Mounts": []}, labels=self.c.labels)
        self.engine.get_backup_candidates.return_value.append(empty)
        (self.source / "document").write_text("kept")
        self.assertTrue(self.engine.perform_backup())
        empty.stop.assert_not_called()
        self.c.start.assert_called_once()

    def test_only_empty_containers_still_fail(self):
        self.c.attrs["Mounts"] = []
        self.failure()
        self.c.stop.assert_not_called()

    def test_missing_source_stops_before_downtime(self):
        self.engine.get_container_volumes.return_value = [str(self.root / "not-mounted")]
        self.failure()
        self.c.stop.assert_not_called()

    def test_nested_bind_does_not_cover_parent(self):
        from app.snapshot import covered, mounted_sources
        info = self.root / "mountinfo"
        info.write_text("1 2 0:1 / / rw - overlay overlay rw\n"
                        r"2 1 1:1 / /hostfs/srv/a\040b ro - ext4 /dev/test ro" + "\n")
        mounts = mounted_sources(info)
        self.assertFalse(covered("/hostfs/srv", mounts))
        self.assertTrue(covered("/hostfs/srv/a b/child", mounts))
        self.assertTrue(covered("/hostfs/srv", {Path("/hostfs")}))

    @patch("app.engine.ArchiveStore")
    def test_missing_mount_keeps_other_containers(self, store):
        store.return_value.retry.return_value = []
        missing = Mock(id="def", status="running", labels=self.c.labels)
        missing.name = "missing"
        missing.attrs = {"Mounts": [{"Source": "/missing", "Destination": "/data", "Type": "bind"}]}
        self.engine.get_backup_candidates.return_value.append(missing)
        self.engine.get_container_volumes.side_effect = lambda c: [
            str(self.source if c is self.c else self.root / "missing")]
        (self.source / "document").write_text("kept")
        self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "partial")
        missing.stop.assert_not_called()
        self.c.start.assert_called_once()
        self.assertTrue(store.return_value.publish.call_args.args[2])
        store.return_value.prune.assert_not_called()

    @patch("app.engine.ArchiveStore")
    def test_special_files_and_explicit_exceptions(self, store):
        store.return_value.retry.return_value = []
        store.return_value.publish.side_effect = lambda path, *_: path.rename(self.output / path.name)
        os.mkfifo(self.source / "pipe")
        (self.source / "data").write_text("kept")
        (self.source / "timezone").symlink_to("/etc/localtime")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.source / "ipc"))
            self.assertFalse(self.engine.perform_backup())
            self.assertEqual(self.state()["last_status"], "partial")
            self.assertEqual(len(self.state()["issues"]), 3)
            store.return_value.prune.assert_not_called()
            allowed = ["hostfs" + str(self.source / name) for name in ("pipe", "ipc", "timezone", "data")]
            with patch.dict(os.environ, APPROVED_OMISSIONS=json.dumps(allowed)):
                self.assertTrue(self.engine.perform_backup())
        self.assertTrue((self.source / "pipe").is_fifo())
        self.assertTrue((self.source / "ipc").is_socket())
        archive, = self.output.glob("Backup_*.7z")
        subprocess.run(["7z", "x", str(archive)], input=self.password + "\n",
                       text=True, capture_output=True, check=True, cwd=self.root)
        subprocess.run(["tar", "-xf", "hostfs.tar"], check=True, cwd=self.root)
        tree = self.root / "hostfs" / str(self.source).lstrip("/")
        self.assertEqual([entry.name for entry in tree.iterdir()], ["data"])

    def test_transient_scan_failure_is_retried(self):
        from app.snapshot import source_size
        with patch("app.snapshot.subprocess.run", side_effect=[
                subprocess.CalledProcessError(1, "du"), Mock(stdout=b"11\tdata")]) as run:
            self.assertEqual(source_size("/data", 10), 11)
            self.assertEqual(run.call_count, 2)

    @patch("app.engine.ArchiveStore")
    def test_scan_timeout_does_not_cancel_other_sources(self, store):
        store.return_value.retry.return_value = []
        slow = self.root / "slow"
        slow.mkdir()
        (self.source / "good").write_text("kept")
        self.engine.get_container_volumes.return_value.append(str(slow))

        def size(path, timeout):
            self.assertEqual(timeout, 17)
            if path == str(slow):
                raise subprocess.TimeoutExpired("du", timeout)
            return 4

        with patch.dict(os.environ, SCAN_TIMEOUT_SECONDS="17"), patch("app.snapshot.source_size", size):
            self.assertFalse(self.engine.perform_backup())
        self.assertIn("slow", self.state()["issues"][0])
        self.assertEqual(self.state()["last_status"], "partial")
        store.return_value.prune.assert_not_called()

    def test_every_scan_failed_keeps_services_running(self):
        with patch("app.snapshot.source_size", side_effect=OSError):
            self.failure()
        self.c.stop.assert_not_called()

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
        (self.source / r"a\b.txt").write_text("literal")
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
        store.return_value.retry.return_value = []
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

    @unittest.skipUnless(shutil.which("7z"), "requires 7z")
    def test_hash_mismatch_then_verified_retry(self):
        import hashlib
        objects = {}
        mismatch = True
        def remote(args, **kwargs):
            if args[0] == "copyto":
                objects[args[2]] = Path(args[1]).read_bytes()
                return Mock(returncode=0)
            self.assertEqual(args[0], "lsjson")
            data = objects[args[-1]]
            digest = "wrong" if mismatch else hashlib.sha256(data).hexdigest()
            return Mock(returncode=0, stdout=json.dumps({
                "Size": len(data), "Hashes": {"SHA-256": digest}}))
        self.engine._run_rclone.side_effect = remote
        (self.source / "config").write_bytes(os.urandom(120))
        self.failure()
        self.assertNotIn("last_success", self.state())
        mismatch = False
        self.assertTrue(self.engine.perform_backup())
        self.assertEqual(len(objects), 2)
        self.assertFalse(list(self.output.glob("*.7z")))
        self.assertEqual(self.state()["last_status"], "success")
        self.engine._send_healthcheck.assert_called_with("success")

    def test_includes_stopped_candidates(self):
        self.engine.client.containers.list.return_value = [self.c]
        self.assertEqual(BackupEngine.get_backup_candidates(self.engine), [self.c])
        self.assertTrue(self.engine.client.containers.list.call_args.kwargs["all"])

    def test_ui_cancel_records_failure(self):
        class Cancel(BaseException):
            pass
        with self.assertRaises(Cancel):
            self.engine.perform_backup(progress_callback=Mock(side_effect=Cancel))
        self.assertEqual(self.state()["last_status"], "failed")
        self.engine._send_healthcheck.assert_called_with("failure")

    @patch("app.engine.ArchiveStore")
    def test_retry_is_journaled(self, store):
        def retry():
            self.assertTrue((self.output / "active_job.json").exists())
            return []
        store.return_value.retry.side_effect = retry
        with patch.object(self.engine, "_pack", return_value=self.source):
            self.assertTrue(self.engine.perform_backup())
        store.return_value.prune.assert_called_once_with("full")

    def test_mount_replaced_on_shutdown(self):
        def replace_mount():
            original = self.source.rename(self.root / "original")
            self.source.symlink_to(original)

        self.c.stop.side_effect = replace_mount
        self.failure()
        self.c.start.assert_called_once()
        self.engine._run_rclone.assert_not_called()

    def test_symlink_mount_root(self):
        link = self.root / "alias"
        link.symlink_to(self.source)
        self.engine.get_container_volumes.return_value = [str(link)]
        self.failure()
        self.c.stop.assert_not_called()

    def test_removed_container_does_not_block_recovery(self):
        with Job(self.output) as job:
            job.begin("full")
            job.remember(["old"])
        exc = RuntimeError()
        exc.status_code = 404
        self.engine.client.containers.get.side_effect = exc
        self.engine.recover_interrupted()
        self.assertFalse((self.output / "active_job.json").exists())
        self.api.send_gotify_notification.assert_called()

    def test_retry_restart_does_not_block_other_groups(self):
        with Job(self.output) as job:
            job.begin("full")
            job.remember(["old"])
        self.engine.client.containers.get.side_effect = OSError
        with patch("app.engine.ArchiveStore") as store, patch.object(self.engine, "_pack", return_value=self.source):
            store.return_value.retry.return_value = []
            self.assertFalse(self.engine.perform_backup())
            store.return_value.publish.assert_called_once()
            store.return_value.prune.assert_not_called()
        self.assertEqual(self.state()["last_status"], "partial")
        self.assertIn("old", json.loads((self.output / "active_job.json").read_text())["ids"])

    def test_notification_unavailable_falls_back(self):
        self.api.send_gotify_notification.return_value = False
        with patch.dict(os.environ, BACKUP_PASSWORD=""):
            self.assertFalse(self.engine.perform_portainer_backup())
        self.engine._send_healthcheck.assert_called_with("failure")

    @patch("app.engine.subprocess.run")
    def test_timeout_logs_redacted_retry(self, run):
        self.engine.rclone_config = str(self.source)
        run.side_effect = subprocess.TimeoutExpired([], 2, stderr=b"retry https://example.invalid/path")
        BackupEngine._run_rclone(self.engine, ["copyto"])
        logs = str(self.engine._log.call_args_list)
        self.assertIn("retry", logs)
        self.assertNotIn("example.invalid", logs)

    @patch("app.engine.ArchiveStore")
    def test_intermediate_symlink_prevents_false_success(self, store):
        store.return_value.retry.return_value = []
        outside = self.root / "outside"
        (outside / "data").mkdir(parents=True)
        (self.source / "alias").symlink_to(outside)
        self.engine.get_container_volumes.return_value.append(str(self.source / "alias/data"))
        with patch.object(self.engine, "_pack", return_value=self.source):
            self.assertFalse(self.engine.perform_backup())
        self.assertEqual(self.state()["last_status"], "partial")
        store.return_value.prune.assert_not_called()
        self.assertIn("alias/data", self.state()["issues"][0])

    def test_scheduler_recovers_before_first_sleep(self):
        from app import scheduler_service
        with patch.object(scheduler_service, "BackupEngine") as factory, patch(
                "time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                scheduler_service.scheduler_loop()
            factory.return_value.recover_interrupted.assert_called_once()

    def test_gotify_delivery_error_returns_false(self):
        from app import api_handlers
        handler = api_handlers.APIHandler.__new__(api_handlers.APIHandler)
        handler.gotify_url = "https://example.invalid"
        handler.gotify_token = secrets.token_hex()
        handler.verify_ssl = True
        handler.session = Mock()
        handler.session.post.side_effect = OSError
        with patch.object(api_handlers.requests.exceptions, "RequestException", OSError):
            self.assertFalse(handler.send_gotify_notification("test", "test"))

    def test_inventory_includes_stopped_and_respects_opt_out(self):
        del self.engine.get_container_volumes
        def item(name, label=None, source="/srv/data", mount="bind"):
            c = Mock(status="exited", labels={} if label is None else {"backup.enable": label})
            c.name = name
            c.attrs = {"Mounts": [{"Source": source, "Type": mount}]}
            return c
        self.engine.client.containers.list.return_value = [
            item("git"), item("db", "true"), item("ignored", "false"),
            item("temporary", mount="tmpfs"), item("system", source="/etc/timezone"),
            item("assets", mount="volume"), item("typo", "TRUE")]
        self.assertEqual(self.engine.unprotected_containers(), ["assets", "git", "typo"])
        self.engine.client.containers.list.assert_called_once_with(all=True)

    def test_full_success_reports_inventory(self):
        with patch.object(self.engine, "unprotected_containers", return_value=["git-data"]):
            self.engine._notify("full", "success")
        self.assertIn("git-data", self.api.send_gotify_notification.call_args.args[1])

    def test_docker_failure_is_not_empty_inventory(self):
        self.engine.client.containers.list.side_effect = OSError
        self.assertIsNone(self.engine.unprotected_containers())

    @patch.dict(os.environ, BACKUP_MODE="restic")
    @patch("app.engine.Restic")
    def test_restic_uses_tree_and_probes_before_stop(self, backend):
        backend.return_value.backup.return_value = {"total_bytes_processed": 84}
        with patch.object(self.engine, "_pack") as pack:
            self.assertTrue(self.engine.perform_backup())
            pack.assert_not_called()
        backend.return_value.catalog.assert_called_once()
        backend.return_value.backup.assert_called_once()
        self.assertEqual(self.state()["last_size_bytes"], 84)

    @patch.dict(os.environ, BACKUP_MODE="restic")
    @patch("app.engine.Restic")
    def test_missing_repository_does_not_stop_services(self, backend):
        backend.return_value.catalog.side_effect = RuntimeError
        self.failure()
        self.c.stop.assert_not_called()
