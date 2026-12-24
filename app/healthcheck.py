"""Docker liveness check for the scheduler event loop."""
import time
from pathlib import Path

MARKER = Path("/tmp/backup-guard-scheduler.alive")


def healthy(path=MARKER):
    try:
        return 0 <= time.time() - path.stat().st_mtime < 90
    except OSError:
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
