"""Offline smoke test for the built image. Only uses synthetic disposable data."""
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from app.recovery import Recovery, write_map
from app.restic import Restic


def trial(root):
    password = root / "password"
    password.write_text(secrets.token_hex(32))
    password.chmod(0o600)
    config = root / "rclone.conf"
    config.write_text(f"[trial]\ntype = alias\nremote = {root}/remote\n")
    (root / "remote").mkdir()
    os.environ.update(RESTIC_PASSWORD_FILE=str(password), BACKUP_SOURCE_ID="test-pi",
                      RESTIC_REPOSITORY="", MIN_FREE_MB="0", RETENTION_DAYS="0")
    engine = SimpleNamespace(backup_root=str(root), rclone_config=str(config),
                             _get_rclone_target_path=lambda: "trial:sample", _notify=print)
    store = Restic(engine)
    store.initialize()
    stage = root / "stage"
    tree = stage / "hostfs"
    tree.mkdir(parents=True)
    (tree / "stable").write_bytes(os.urandom(8 * 1024**2))
    snapshots = []
    for version in ("one", "two"):
        started = time.monotonic()
        (tree / "change").write_text(version)
        write_map(stage, [], [], [], "full")
        summary = store.backup(stage, "full", False)
        snapshots.append((summary["snapshot_id"], version, summary["data_added"]))
        print(json.dumps({"version": version, "seconds": round(time.monotonic() - started, 2),
                          "added": summary["data_added"], "processed": summary["total_bytes_processed"]}),
              flush=True)
    assert snapshots[1][2] < snapshots[0][2]
    for sid, value, _ in snapshots:
        directory = store.restore(Recovery(engine), sid)
        assert (directory / "hostfs/change").read_text() == value
        assert (directory / "hostfs/stable").read_bytes() == (tree / "stable").read_bytes()
    peak = Path("/sys/fs/cgroup/memory.peak")
    print("Both snapshots verified. Peak MiB:", round(int(peak.read_text()) / 1024**2, 1)
          if peak.exists() else "unavailable")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        trial(Path(work))
