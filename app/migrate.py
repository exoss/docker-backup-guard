"""Offline v1.3 configuration migration. No Docker API or cloud access."""
import argparse
from io import StringIO
import os
from pathlib import Path
import re
import sys
import tempfile

from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values

from app.access import password_hash, valid_password
from app.layout import CURRENT, mounted_file
from app.security import atomic_write
from app.settings import SECRETS
from app.snapshot import Job


class MigrationError(RuntimeError):
    pass


def read(path):
    if path.is_symlink() or not path.is_file():
        raise MigrationError(f"Expected a regular file at {path}")
    return path.read_bytes().decode("utf-8")


def prepare(env, remote, key):
    """Validate old settings and construct a private, non-interpolated v2 file."""
    values = dotenv_values(stream=StringIO(env), interpolate=False)
    if not values.get("BACKUP_PASSWORD"):
        raise MigrationError("Put the original BACKUP_PASSWORD in a private copy of the old config first.")
    if any(v and "${" in v for v in values.values()):
        raise MigrationError("Resolve variable references in a private copy before migration.")
    name = values.get("RCLONE_REMOTE_NAME", "remote")
    if not name or not re.search(r"(?m)^\s*\[" + re.escape(name) + r"\]\s*$", remote):
        raise MigrationError("Configured remote missing from the original rclone file.")
    if key == "":
        raise MigrationError("Restore the empty key file before migration.")
    cipher = Fernet(key.encode()) if key else None
    if not values.get("VERIFY_SSL"):
        print("VERIFY_SSL will default to true. Test certificates and final service URLs.", file=sys.stderr)
    updated = {}
    endpoints = {}
    for name in SECRETS | {"WEB_UI_PASSWORD"}:
        value = values.get(name)
        if not value:
            continue
        if value.startswith("ENC("):
            if not cipher or not value.endswith(")"):
                raise MigrationError("Restore the original encryption key first.")
            value = cipher.decrypt(value[4:-1].encode()).decode()
        if name in ("HEARTBEAT_URL", "HEALTHCHECK_URL"):
            endpoints[name] = value.strip().split("?")[0].rstrip("/")
        if name == "WEB_UI_PASSWORD":
            # Never reactivate an old default password.
            updated[name] = password_hash(value) if valid_password(value) else ""
        elif cipher:
            updated[name] = "ENC(" + cipher.encrypt(value.encode()).decode() + ")"
    if endpoints.get("HEARTBEAT_URL") and endpoints["HEARTBEAT_URL"] == endpoints.get("HEALTHCHECK_URL"):
        print("Shared monitor endpoint. Heartbeat will be suppressed.", file=sys.stderr)
    lines, seen = [], set()
    for line in env.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            lines.append(line)
            continue
        name, sep, _ = re.sub(r"^export\s+", "", line.strip()).partition("=")
        name = name.strip()
        if not sep or name in seen or name not in values or not re.fullmatch(r"[a-zA-Z_]\w*", name):
            raise MigrationError("Resolve invalid, multiline or duplicate settings first.")
        seen.add(name)
        if name not in ("ENCRYPTION_SALT", "RCLONE_CONFIG_PATH"):
            lines.append(f"{name}={updated[name]}" if name in updated else line)
    return "\n".join(lines) + "\n"


def matching_file(path, content):
    if not os.path.lexists(path):
        return False
    if read(path) != content or path.stat().st_mode & 0o077:
        raise MigrationError(f"Conflicting or non-private destination at {path}")
    return True


def install(path, content):
    """Publish without replacing another installation, even after an interruption."""
    if matching_file(path, content):
        return
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "complete"
        atomic_write(staged, content)
        os.link(staged, path)
        sync_directory(path.parent)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def migrate(action, layout=CURRENT, legacy=Path("/legacy"), vault=Path("/migration"),
            initialize_key=False):
    if action not in ("check", "apply", "rollback"):
        raise MigrationError("Unknown migration action.")
    if layout.legacy:
        raise MigrationError("Run the offline migration service with the new mounts.")
    with Job(layout.backups) as job:
        if job.path.exists() or (layout.backups / "restore_active.json").exists():
            raise MigrationError("Finish the pending backup or recovery before migration.")
        bundle = vault / "v1.3.0"
        marker = layout.marker
        state = read(marker) if os.path.lexists(marker) else None
        if state not in (None, "installing", "ready", "rolled-back"):
            raise MigrationError("Unknown migration state.")
        originals = {"config.env": read(mounted_file(legacy / "env", "config.env")),
                     "rclone.conf": read(mounted_file(legacy / "rclone", "rclone.conf"))}
        old_key = layout.backups / "secret.key"
        if os.path.lexists(old_key):
            originals["secret.key"] = read(old_key)
        targets = {"config.env": layout.config, "rclone.conf": layout.rclone,
                   "secret.key": layout.key}

        if bundle.exists():
            for name in targets:
                saved = bundle / "original" / name
                if (read(saved) if saved.exists() else None) != originals.get(name):
                    if action != "rollback":
                        raise MigrationError("Original files changed. Reconcile both copies per docs/UPGRADE.md.")
                    print("Original files changed. Verify the old configuration before startup.", file=sys.stderr)
            prepared = {name: read(bundle / "prepared" / name) for name in targets}
        else:
            if state is not None:
                raise MigrationError("Missing protected snapshot. Restore the migration directory.")
            key = originals.get("secret.key")
            # Validate encrypted values before ever offering a key for plaintext-only installs.
            config = prepare(originals["config.env"], originals["rclone.conf"], key)
            if not key:
                if not initialize_key:
                    raise MigrationError("No previous key. For plaintext-only settings use --initialize-key.")
                key = Fernet.generate_key().decode()
                config = prepare(originals["config.env"], originals["rclone.conf"], key)
            prepared = dict(originals, **{"config.env": config, "secret.key": key})

        if state is None and any(os.path.lexists(p) for p in targets.values()):
            raise MigrationError("Destination already populated. No files replaced.")
        if action == "rollback":
            if state is None:
                raise MigrationError("No migration to roll back.")
            if state != "installing":
                atomic_write(marker, "rolled-back")
            return "New startup disabled. Restart the original Compose project with its original files."
        if state in ("ready", "rolled-back") and all(p.is_file() for p in targets.values()):
            # Dashboard edits and OAuth refreshes belong to the current installation.
            if not matching_file(layout.key, prepared["secret.key"]):
                raise MigrationError("Missing migrated key.")
            for path in (layout.config, layout.rclone):
                if path.stat().st_mode & 0o077:
                    raise MigrationError(f"Non-private destination at {path}")
            prepare(read(layout.config), read(layout.rclone), read(layout.key))
            if state == "ready":
                return "Already migrated. Current settings preserved."
            if action == "check":
                return "Ready to resume with the current settings."
            atomic_write(marker, "ready")
            return "Resumed. Current settings preserved."
        if state in ("ready", "rolled-back"):
            raise MigrationError("Incomplete destination. Restore the current files before resuming.")
        if state == "installing":
            for name, path in targets.items():
                matching_file(path, prepared[name])
        if action == "check":
            return "Source validated. No changes made to configuration."
        if not bundle.exists():
            vault.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=vault) as tmp:
                stage = Path(tmp) / "bundle"
                for folder, files in (("original", originals), ("prepared", prepared)):
                    for name, content in files.items():
                        atomic_write(stage / folder / name, content)
                sync_directory(stage)
                stage.rename(bundle)
                sync_directory(vault)
        atomic_write(marker, "installing")
        for name in ("secret.key", "rclone.conf", "config.env"):
            install(targets[name], prepared[name])
        atomic_write(marker, "ready")
        login = dotenv_values(stream=StringIO(prepared["config.env"]), interpolate=False)
        if not login.get("WEB_UI_PASSWORD") or not login.get("WEB_UI_USERNAME"):
            return "Migrated. Set the dashboard login locally with python -m app.settings."
        return "Migrated. Confirm source mounts, backup and recovery before retiring the old setup."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "apply", "rollback"))
    parser.add_argument("--initialize-key", action="store_true", help="Only for plaintext-only installs")
    args = parser.parse_args()
    try:
        print(migrate(args.action, initialize_key=args.initialize_key))
    except (OSError, InvalidToken, ValueError) as exc:
        sys.exit(f"Migration stopped ({type(exc).__name__}). Check mounts, permissions and original key.")
    except RuntimeError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
