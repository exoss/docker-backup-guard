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

    def select(self, *paths, private=()):
        mounts = [{"Type": "bind", "Source": str(p)} for p in paths]
        with patch.object(guard_sources, "docker", return_value="abc") as docker, \
                patch.object(guard_sources, "inspect", return_value=[["app", mounts]]):
            result = guard_sources.discover([self.root], private)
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
                self.select(path)
        with self.assertRaises(ValueError):
            self.select(self.data, private=[self.data / "keys"])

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
