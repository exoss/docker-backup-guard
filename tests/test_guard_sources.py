import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import guard_sources


class SourceSelection(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data = self.root / "app"
        self.data.mkdir()

    def select(self, *paths, private=(), restricted=False):
        mounts = [{"Type": "bind", "Source": str(p)} for p in paths]
        with patch.object(guard_sources, "docker", return_value="abc") as docker, \
                patch.object(guard_sources, "inspect", return_value=[["app", mounts]]):
            result = guard_sources.discover([self.root] if restricted else [], private)
            docker.assert_called_once_with("ps", "-aq", "--no-trunc", "--filter",
                                           "label=backup.enable=true")
            return result

    def test_only_selected_subtree(self):
        child = self.data / "a"
        child.touch()
        self.assertEqual(self.select(child, self.data, self.data, "/etc/localtime"), [
            {"type": "bind", "source": str(self.data), "target": "/hostfs" + str(self.data),
             "read_only": True, "bind": {"create_host_path": False}}])

    def test_root_outside_symlink_and_private_storage_rejected(self):
        link = self.root / "link"
        link.symlink_to(self.data)
        for path in (self.root, self.root.with_name("outside-root"), link):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.select(path, restricted=True)
        with self.assertRaises(ValueError):
            self.select(self.data, private=[self.data / "keys"])

    def test_unrestricted_sources_and_system_exclusions(self):
        other = self.root / "other disk" / "config"
        other.parent.mkdir()
        other.touch()
        selected = self.select(self.data, other, "/", "/proc/self", "/var/run/docker.sock")
        self.assertEqual({m["source"] for m in selected}, {str(self.data), str(other)})
        for path in ("/var/lib/docker/containers", "/var/lib/docker/volumes", "/var/lib", "//"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.select(path)
        link = self.root / "link"
        link.symlink_to(other)
        with self.assertRaises(ValueError):
            self.select(link)

    def test_custom_docker_data_root_keeps_engine_mapping(self):
        path = self.data / "_data"
        path.mkdir()
        mount = {"Type": "volume", "Source": str(path), "Name": "app"}
        with patch.object(guard_sources, "docker", return_value="abc"), \
                patch.object(guard_sources, "inspect", return_value=[["app", [mount]]]):
            self.assertEqual(guard_sources.discover([], [])[0]["target"], "/hostfs" + str(path))

    def test_standard_volume_without_bind_permission(self):
        path = self.data / "_data"
        path.mkdir()
        mount = {"Type": "volume", "Source": str(path), "Name": "app"}
        with patch.object(guard_sources, "VOLUMES", self.root), \
                patch.object(guard_sources, "docker", return_value="abc"), \
                patch.object(guard_sources, "inspect", return_value=[["app", [mount]]]):
            self.assertEqual(guard_sources.discover([], [])[0]["target"], str(path))
            mount["Name"] = "other"
            with self.assertRaises(ValueError):
                guard_sources.discover([], [])

    def test_bad_path_does_not_block_independent_mounts(self):
        mounts = [{"Type": "bind", "Source": str(p)}
                  for p in (self.data, self.root / "missing")]
        errors = []
        with patch.object(guard_sources, "docker", return_value="abc"), \
                patch.object(guard_sources, "inspect", return_value=[["app", mounts]]):
            selected = guard_sources.discover([], [], errors)
        self.assertEqual([m["source"] for m in selected], [str(self.data)])
        self.assertEqual(len(errors), 1)

    def test_prepare_and_interrupted_refresh(self):
        import json
        from argparse import Namespace

        base = self.root / "docker-compose.yml"
        base.touch()
        target = self.root / "docker-compose.override.yml"
        pending = self.root / ".guard-sources.pending"
        config = {"volumes": [{"type": "bind", "target": "/backups", "source": str(self.data)}]}
        args = Namespace(file=base, project="test", allow_root=[], apply=True, prepare=True)

        def docker(*cmd):
            if "--format" in cmd:
                return json.dumps({"services": {guard_sources.SERVICE: config}})
            return ""

        with patch.object(guard_sources, "docker", side_effect=docker), \
                patch.object(guard_sources, "activate") as activate:
            target.write_text("manual")
            with self.assertRaisesRegex(ValueError, "unmanaged"):
                guard_sources.reconcile(args)
            self.assertEqual(target.read_text(), "manual")
            target.unlink()
            guard_sources.reconcile(args)
            prepared = target.read_text()
            args.prepare = False
            guard_sources.reconcile(args)
            activate.assert_not_called()
            pending.write_text(json.dumps("stale"))
            activate.side_effect = OSError("interruption")
            with self.assertRaises(OSError):
                guard_sources.reconcile(args)
            self.assertTrue(pending.exists())
            activate.side_effect = None
            guard_sources.reconcile(args)
            self.assertEqual(target.read_text(), prepared)
            self.assertFalse(pending.exists())
