import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.snapshot import Job, plan_groups, copy_path, roots


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_nested_paths_and_shared_mounts(self):
        paths = ["/opt/data/logs", "/opt/data2", "/opt/data/.", "/opt/data"]
        self.assertEqual(roots(paths), ["/opt/data", "/opt/data2"])
        groups = plan_groups({"one": ["a"], "two": ["b"], "three": ["c"]},
                             dict(a=paths[:1], b=paths[2:], c=paths[1:2]))
        self.assertEqual(groups, [["a", "b"], ["c"]])

    def test_copy_into_existing_directory(self):
        source = self.root / "source"
        source.mkdir()
        (source / "logs").mkdir()
        (source / "link").symlink_to("logs")
        dest = self.root / "tree"
        target = dest / str(source).lstrip("/")
        target.mkdir(parents=True)
        copy_path(str(source), dest, 10)
        self.assertTrue((target / "link").is_symlink())
        self.assertTrue((target / "logs").is_dir())
        self.assertFalse((target / "source").exists())

    def test_other_process_excluded(self):
        with Job(self.root):
            result = subprocess.run([sys.executable, "-c",
                "from app.snapshot import Job; import sys\ntry:\n with Job(sys.argv[1]): pass\nexcept BlockingIOError: sys.exit(7)",
                str(self.root)])
            self.assertEqual(result.returncode, 7)

    def test_interrupted_recovery(self):
        client = Mock()
        container = client.containers.get.return_value
        container.status = "exited"
        with Job(self.root) as job:
            stage = job.begin("full")
            job.remember(["running"])
        with Job(self.root) as job:
            self.assertEqual(job.recover(client), "full")
            self.assertFalse(stage.exists())
            client.containers.get.assert_called_once_with("running")
            container.start.assert_called_once()
            self.assertIsNone(job.recover(client))

    def test_killed_writer_leaves_recoverable_job(self):
        result = subprocess.run([sys.executable, "-c", """
from app.snapshot import Job
import os, signal, sys
with Job(sys.argv[1]) as job:
    stage = job.begin('full')
    (stage / 'file').write_bytes(b'data')
    job.remember(['abc'])
    os.kill(os.getpid(), signal.SIGKILL)
""", str(self.root)])
        self.assertEqual(result.returncode, -9)
        client = Mock()
        client.containers.get.return_value.status = "exited"
        with Job(self.root) as job:
            self.assertEqual(job.recover(client), "full")
        client.containers.get.return_value.start.assert_called_once()
        self.assertFalse(list(self.root.glob("temp_*")))
