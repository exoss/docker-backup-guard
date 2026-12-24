"""Resolve only the documented v1.3 and current bind mounts."""
import os
from dataclasses import dataclass
from pathlib import Path


def mounted_file(path, child):
    return path / child if path.is_dir() else path


@dataclass(frozen=True)
class Layout:
    config: Path
    rclone: Path
    key: Path
    backups: Path
    legacy: bool

    @property
    def marker(self):
        return self.config.parent / ".upgrade-v130"

    def previous_install(self):
        history = ("secret.key", "archive_index.json", "backup_state.json", "active_job.json",
                   "restore_active.json")
        return (self.legacy or self.marker.exists() or self.key.exists()
                or any((self.backups / name).exists() for name in history)
                or (not self.config.is_file() and any(self.backups.glob("*.7z"))))

    def check_start(self):
        if self.legacy and self.marker.exists():
            raise RuntimeError("Mixed configuration mounts. Use only one Compose layout.")
        if self.marker.exists() and self.marker.read_text() != "ready":
            raise RuntimeError("Migration incomplete or rolled back. Run the migration helper.")
        if not self.legacy and self.marker.exists() and not (self.key.is_file() and self.rclone.is_file()):
            raise RuntimeError("Missing migrated key or rclone configuration. Check the mounts.")
        if self.previous_install() and not self.config.is_file():
            raise RuntimeError("Existing backup data detected. Restore settings or run migration.")
        if self.legacy and not self.rclone.is_file():
            raise RuntimeError("Missing v1.3 rclone mount. Check the original Compose file.")


def detect(root, backups, key):
    env = root / ".env"
    old_remote = root / "rclone.conf"
    legacy = env.is_file() or old_remote.exists()
    if legacy:
        return Layout(mounted_file(env, "config.env"), mounted_file(old_remote, "rclone.conf"),
                      backups / "secret.key", backups, True)
    return Layout(env / "config.env", env / "rclone.conf", key, backups, False)


# A host checkout can still use its own .env file for development.
if Path.cwd() == Path("/app"):
    CURRENT = detect(Path("/app"), Path("/backups"),
                     Path(os.getenv("BACKUP_GUARD_KEY_FILE", "/run/guard-keys/secret.key")))
else:
    CURRENT = Layout(mounted_file(Path(".env"), "config.env"), Path("config/guard/rclone.conf"),
                     Path(os.getenv("BACKUP_GUARD_KEY_FILE", "keys/secret.key")), Path("backups"), False)
