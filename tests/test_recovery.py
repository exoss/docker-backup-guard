import io
import json
import os
import secrets
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.recovery import Recovery, check_tar, write_map, verify


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = SimpleNamespace(backup_root=tmp.name, _get_rclone_target_path=lambda: "test:dir",
                                      _run_rclone=Mock())
        self.reader = Recovery(self.engine)
        self.key = secrets.token_hex()
        self.stage = self.root / "stage"
        self.tree = self.stage / "hostfs/opt/demo"
        self.tree.mkdir(parents=True)
        self.file = self.tree / "config"
        self.file.write_bytes(os.urandom(100))
        self.file.chmod(0o640)
        os.link(self.file, self.tree / "hard")
        (self.tree / "link").symlink_to("config")

    def pack(self, member):
        subprocess.run(["7z", "a", "-p", "-mhe=on", str(self.root / "Backup_demo.7z"), member],
                       input=(self.key + "\n") * 2, cwd=self.stage, check=True,
                       text=True, capture_output=True)

    def mapped(self):
        mount = {"Source": "/opt/demo", "Destination": "/data", "Type": "bind"}
        c = SimpleNamespace(attrs={"Mounts": [mount]}, id="abc", name="demo",
                            labels={"com.docker.compose.project": "stack"})
        write_map(self.stage, [c], ["/hostfs/opt/demo"], [], "full")
        subprocess.run(["tar", "--format=posix", "-cf", "hostfs.tar", "hostfs",
                        "restore_map.json", "files.jsonl"], cwd=self.stage, check=True)
        self.pack("hostfs.tar")

    def test_map_omits_missing_child_of_copied_mount(self):
        mounts = [dict(Source=source, Destination="/data", Type="bind")
                  for source in ("/opt/demo", "/opt/demo/localtime")]
        container = SimpleNamespace(attrs={"Mounts": mounts}, name="demo", labels={})
        write_map(self.stage, [container], ["/hostfs/opt/demo"], ["excluded link"], "full")
        meta = verify(self.stage)
        self.assertEqual([m["source"] for m in meta["mounts"]], ["/opt/demo"])
        self.assertEqual(meta["capture"], "partial")

    def test_optional_partial_legacy_recovery(self):
        (self.tree / "external*").symlink_to("/etc/localtime")
        (self.tree / "external2").write_text("keep")
        os.mkfifo(self.tree / "pipe")
        subprocess.run(["tar", "-cf", "hostfs.tar", "hostfs"], cwd=self.stage, check=True)
        self.pack("hostfs.tar")
        with self.assertRaises(ValueError):
            self.reader.prepare("Backup_demo.7z", False, self.key)
        out = self.reader.prepare("Backup_demo.7z", False, self.key, partial_legacy=True)
        self.assertEqual(json.loads((out / "result.json").read_text())["layout"], "partial_legacy")
        self.assertCountEqual(json.loads((out / "omissions.json").read_text()),
                              ["hostfs/opt/demo/external*", "hostfs/opt/demo/pipe"])
        tree = out / "hostfs/opt/demo"
        self.assertFalse(os.path.lexists(tree / "external*"))
        self.assertFalse(os.path.lexists(tree / "pipe"))
        self.assertEqual((tree / "external2").read_text(), "keep")
        self.assertTrue((tree / "link").is_symlink())

    def test_mapped_archive_never_skips_entries(self):
        (self.tree / "external").symlink_to("/etc/localtime")
        self.mapped()
        with self.assertRaisesRegex(ValueError, "mapped"):
            self.reader.prepare("Backup_demo.7z", False, self.key, partial_legacy=True)

    def test_linux_backslash_filename_roundtrip(self):
        name = r"a\b.txt"
        (self.tree / name).write_text("literal")
        self.mapped()
        out = self.reader.prepare("Backup_demo.7z", False, self.key)
        target = self.reader.export(out, "hostfs/opt/demo/" + name)
        self.assertEqual((target / name).read_text(), "literal")

    def test_roundtrip(self):
        self.mapped()
        self.assertEqual(self.reader.catalog(False), ["Backup_demo.7z"])
        result = self.reader.prepare("Backup_demo.7z", False, self.key)
        out = result / "hostfs/opt/demo"
        self.assertEqual((out / "config").read_bytes(), self.file.read_bytes())
        self.assertTrue((out / "hard").samefile(out / "config"))
        self.assertTrue((out / "link").is_symlink())
        self.assertEqual(json.loads((result / "restore_map.json").read_text())["mounts"][0]["consumers"][0]["service"], "demo")
        (out / "config").write_text("changed")
        with self.assertRaises(ValueError):
            verify(result)

    def test_wrong_password_and_existing_files(self):
        self.mapped()
        with self.assertRaises(Exception):
            self.reader.prepare("Backup_demo.7z", False, secrets.token_hex())
        self.assertEqual(self.reader.ready(), [])
        self.assertTrue(self.file.exists())

    def test_legacy_and_index_free_remote(self):
        (self.tree / "link").unlink()
        self.pack("hostfs")
        def run(args, **kw):
            if args[0] == "lsjson":
                return Mock(returncode=0, stdout='[{"Name":"Backup_demo.7z","Size":4096}]')
            Path(args[2]).write_bytes((self.root / "Backup_demo.7z").read_bytes())
            return Mock(returncode=0)
        self.engine._run_rclone.side_effect = run
        name, = self.reader.catalog(True)
        out = self.reader.prepare(name, True, self.key)
        self.assertEqual((out / "hostfs/opt/demo/config").read_bytes(), self.file.read_bytes())

    def test_reject_unsafe_paths(self):
        for name in ("../escape", "/absolute", "hostfs/../file", "other"):
            with self.subTest(name=name):
                path = self.stage / "bad.tar"
                with tarfile.open(path, "w") as archive:
                    archive.addfile(tarfile.TarInfo(name), io.BytesIO())
                with self.assertRaises(ValueError):
                    check_tar(path)

    def test_failed_or_short_export_is_never_published(self):
        from unittest.mock import patch
        self.mapped()
        result = self.reader.prepare("Backup_demo.7z", False, self.key)
        for interrupted in (True, False):
            def copy(args, **kwargs):
                Path(args[-1]).write_bytes(b"x")
                if interrupted:
                    raise subprocess.CalledProcessError(1, args)

            with patch("app.recovery.subprocess.run", copy):
                with self.assertRaises(subprocess.CalledProcessError if interrupted else ValueError):
                    self.reader.export(result, "hostfs/opt/demo/config")
            self.assertEqual(list(self.reader.workspace.iterdir()), [result])
        target = self.reader.export(result, "hostfs/opt/demo")
        self.assertEqual((target / "demo/config").read_bytes(), self.file.read_bytes())

    def test_selected_file_export(self):
        self.mapped()
        result = self.reader.prepare("Backup_demo.7z", False, self.key)
        target = self.reader.export(result, "hostfs/opt/demo/config")
        self.assertEqual((target / "config").read_bytes(), self.file.read_bytes())
        with self.assertRaises(ValueError):
            self.reader.export(result, "hostfs/../files.jsonl")

    def test_version_130(self):
        subprocess.run(["tar", "-cf", "hostfs.tar", "hostfs"], cwd=self.stage, check=True)
        self.pack("hostfs.tar")
        out = self.reader.prepare("Backup_demo.7z", False, self.key)
        self.assertEqual(json.loads((out / "result.json").read_text())["layout"], "tar")

    def test_portainer_export(self):
        subprocess.run(["tar", "-czf", "export.tar.gz", "hostfs"], cwd=self.stage, check=True)
        self.pack("export.tar.gz")
        out = self.reader.prepare("Backup_demo.7z", False, self.key)
        self.assertTrue((out / "export.tar.gz").is_file())
