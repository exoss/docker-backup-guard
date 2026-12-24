import os
import secrets
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.recovery import Recovery, write_map
from app.restic import Restic


class ResticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = Mock(backup_root=tmp.name, rclone_config=str(self.root / "rclone.conf"))
        self.engine._get_rclone_target_path.return_value = "remote:base"
        self.key = self.root / "secret"
        self.key.write_text(secrets.token_hex())
        env = patch.dict(os.environ, BACKUP_SOURCE_ID="test-pi", RESTIC_PASSWORD_FILE=str(self.key),
                         RESTIC_REPOSITORY=str(self.root / "repo"), MIN_FREE_MB="0")
        env.start()
        self.addCleanup(env.stop)
        self.store = Restic(self.engine)

    def test_explicit_init_only(self):
        with patch.object(self.store, "run", side_effect=RuntimeError) as run:
            with self.assertRaises(RuntimeError):
                self.store.catalog()
            self.assertNotIn("init", str(run.call_args_list))

    def test_separate_destination(self):
        with patch.dict(os.environ, RESTIC_REPOSITORY=""):
            self.assertEqual(Restic(self.engine).repository, "rclone:remote:base/restic/test-pi")

    def test_maintenance_failure_disables_removal(self):
        with patch.object(self.store, "run", side_effect=RuntimeError), patch.object(self.store, "expire") as expire:
            with self.assertRaises(RuntimeError):
                self.store.maintenance("full", "a" * 64)
            expire.assert_not_called()

    @unittest.skipUnless(shutil.which("restic"), "requires Restic")
    def test_real_incremental_and_recovery(self):
        self.store.initialize()
        stage = self.root / "stage"
        tree = stage / "hostfs"
        tree.mkdir(parents=True)
        (tree / "stable").write_bytes(os.urandom(2**20))
        ids = []
        sizes = []
        for value in ["v1", "v2"]:
            (tree / "change").write_text(value)
            write_map(stage, [], [], [], "full")
            summary = self.store.backup(stage, "full", False)
            sizes.append(summary["data_added"])
            ids.append(summary["snapshot_id"])
        self.assertLess(sizes[1], sizes[0])
        self.assertEqual(len(self.store.catalog()), 2)
        for snapshot, value in zip(ids, ("v1", "v2")):
            folder = self.store.restore(Recovery(self.engine), snapshot)
            self.assertEqual((folder / "hostfs/change").read_text(), value)
            self.assertEqual((folder / "hostfs/stable").read_bytes(), (tree / "stable").read_bytes())

    def test_expiry_requires_same_scope_and_verified_sources(self):
        newest, older, keep, partial, missing = [c * 64 for c in "abcde"]
        self.store.state["verified"] = {key: {"scope": "full", "time": age}
                                        for age, key in enumerate([older, missing, keep, partial, newest])}
        snapshots = {key: {"tags": ["full","complete"]} for key in [newest, older, keep]}
        snapshots[partial] = {"tags": ["full", "partial"]}
        with patch.object(self.store, "catalog", return_value=snapshots), patch.object(self.store, "run") as run:
            self.store.expire("full", newest)
            run.assert_called_once_with("forget", "--prune", older)

    def test_check_runs_when_backup_is_idle(self):
        snapshot = "b" * 64
        self.store.state["verified"][snapshot] = {"time": 1, "scope":"full"}
        with patch.object(self.store, "run") as run, patch.object(self.store, "probe", return_value={"capture":"complete"}) as probe:
            self.store.check_if_due()
            self.store.check_if_due()
            run.assert_called_once_with("check")
            probe.assert_called_once_with(snapshot)
        self.engine._notify.assert_called_once()

    def test_partial_never_expires_older_snapshots(self):
        import json
        stage = self.root / "staging"
        stage.mkdir()
        (stage / "restore_map.json").write_text("{}")
        with patch.object(self.store, "run", return_value=json.dumps({
                "message_type":"summary", "snapshot_id":"a" * 64}).encode()), patch.object(
                    self.store, "probe", return_value={"capture":"partial"}), patch.object(
                        self.store, "expire") as expire:
            self.store.backup(stage, "full", True)
            expire.assert_not_called()
            self.assertFalse(self.store.state["verified"])
