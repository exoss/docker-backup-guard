import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.archives import save_json
from app.live import LiveRestore
from app.recovery import write_map
from app.snapshot import Job


class LiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root = base / "backups"
        self.result = root / "recovery" / ("a" * 32)
        self.result.mkdir(parents=True)
        self.targets = base / "targets"
        self.config = {"mounts": {}}
        self.containers = {}
        for name in ("db", "git"):
            host = "/srv/" + name
            self.config["mounts"][host] = host
            for folder, text in [(self.targets, "before"), (self.result / "hostfs", "restored")]:
                path = folder / host[1:]
                path.mkdir(parents=True)
                (path / "row").write_text(text)
            c = Mock(id=name, status="running", labels={})
            c.name = name
            c.attrs = {"Mounts": [{"Source": host, "Type": "bind", "Destination": "/data"}]}
            c.stop.side_effect = lambda c=c, **kwargs: setattr(c, "status", "exited")
            c.start.side_effect = lambda c=c: setattr(c, "status", "running")
            self.containers[name] = c
        client = Mock()
        client.containers.list.return_value = list(self.containers.values())
        client.containers.get.side_effect = self.containers.__getitem__
        self.live = LiveRestore(root, client, self.config, self.targets)
        write_map(self.result, list(self.containers.values()), ["/hostfs/srv"], [], "full")
        save_json(self.result / "result.json", {"name":"Backup_sample.7z", "layout":"mapped"})

    def assert_data(self, text):
        for name in self.containers:
            self.assertEqual((self.targets / "srv" / name / "row").read_text(), text)

    def test_approved_omission_prevents_whole_directory_replacement(self):
        write_map(self.result, list(self.containers.values()), ["/hostfs/srv"], [], "full",
                  omissions=["hostfs/srv/git/timezone"])
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.live.preview(self.result)

    def test_stale_preview_rejected_beyond_sample(self):
        folder = self.targets / "srv/git"
        for i in range(60):
            (folder / str(i)).write_text("old")
        plan = self.live.preview(self.result)
        path = folder / "59"
        stamp = path.stat().st_mtime_ns
        path.write_text("new")
        os.utime(path, ns=(stamp, stamp))
        with self.assertRaisesRegex(ValueError, "Plan changed"):
            self.live.apply(self.result, plan["confirm"])
        self.containers["git"].stop.assert_not_called()
        self.assertEqual(path.read_text(), "new")

    def test_shutdown_write_cancels_before_first_swap(self):
        plan = self.live.preview(self.result)
        path = self.targets / "srv/git/last-write"
        stop = self.live.stop

        def flush(data):
            stop(data)
            path.write_text("saved")

        with patch.object(self.live, "stop", flush), patch("app.live.move") as move:
            with self.assertRaisesRegex(ValueError, "Plan changed"):
                self.live.apply(self.result, plan["confirm"])
            move.assert_not_called()
        self.assertEqual(path.read_text(), "saved")
        self.assert_data("before")
        self.assertTrue(all(c.status == "running" for c in self.containers.values()))

    def test_preview_confirmation_and_stopped_service(self):
        self.containers["db"].status = "exited"
        plan = self.live.preview(self.result)
        self.assert_data("before")
        with self.assertRaises(ValueError):
            self.live.apply(self.result, "wrong")
        self.containers["git"].stop.assert_not_called()
        self.live.apply(self.result, plan["confirm"])
        self.assert_data("restored")
        self.containers["db"].start.assert_not_called()
        self.assertEqual(self.containers["git"].status, "running")

    def test_health_failure_rolls_back_both(self):
        plan = self.live.preview(self.result)
        with patch.object(self.live, "check", side_effect=[RuntimeError(), None]):
            with self.assertRaises(RuntimeError):
                self.live.apply(self.result, plan["confirm"])
        self.assert_data("before")
        self.assertFalse(self.live.journal.exists())

    def test_interrupted_swap_recovery(self):
        plan = self.live.preview(self.result)
        with patch.object(self.live, "start", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.live.apply(self.result, plan["confirm"])
        self.assertTrue(self.live.journal.exists())
        with self.assertRaises(RuntimeError):
            with Job(self.live.root):
                pass
        self.live.resume()
        self.assert_data("before")
        self.assertFalse(self.live.journal.exists())

    def test_changed_mapping_and_partial_blocked(self):
        plan = self.live.preview(self.result)
        self.config["mounts"].pop("/srv/git")
        with self.assertRaises(ValueError):
            self.live.apply(self.result, plan["confirm"])
        data = json.loads((self.result / "restore_map.json").read_text())
        data["capture"] = "partial"
        save_json(self.result / "restore_map.json", data)
        with self.assertRaises(ValueError):
            self.live.preview(self.result)
        self.assert_data("before")

    def test_interruption_after_first_rename(self):
        import app.live
        original = app.live.move
        def crash(src, dest):
            original(src, dest)
            raise KeyboardInterrupt
        plan = self.live.preview(self.result)
        with patch.object(app.live, "move", crash):
            with self.assertRaises(KeyboardInterrupt):
                self.live.apply(self.result, plan["confirm"])
        self.live.resume()
        self.assert_data("before")

    def test_failed_rollback_blocks_backup(self):
        plan = self.live.preview(self.result)
        with patch.object(self.live, "check", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.live.apply(self.result, plan["confirm"])
        self.assertTrue(self.live.journal.exists())
        self.assertTrue(all(c.status == "exited" for c in self.containers.values()))
        self.live.resume()
        self.assert_data("before")
