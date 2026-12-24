"""Private configuration persisted in a mounted directory."""
from pathlib import Path
import re
from threading import RLock

from app.access import password_hash, valid_password
from app.layout import CURRENT
from app.security import atomic_write, encrypt_value

LOCK = RLock()
RCLONE = str(CURRENT.rclone)
SECRETS = {"PORTAINER_TOKEN", "GOTIFY_TOKEN", "BACKUP_PASSWORD", "WEB_UI_USERNAME",
           "HEALTHCHECK_URL", "HEARTBEAT_URL"}
WRITE_ONLY = (SECRETS - {"WEB_UI_USERNAME"}) | {"WEB_UI_PASSWORD"}


def update_file(path, updates):
    if CURRENT.legacy:
        raise ValueError("Migrate the configuration before editing")
    with LOCK:
        try:
            lines = Path(path).read_text().splitlines()
        except FileNotFoundError:
            lines = []
        positions = {}
        for index, line in enumerate(lines):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, _ = re.sub(r"^export\s+", "", line.strip()).partition("=")
            key = key.strip()
            if not sep or not re.fullmatch(r"[a-zA-Z_]\w*", key) or key in positions:
                raise ValueError("Invalid or duplicate setting")
            positions[key] = index
            if key in ("ENCRYPTION_SALT", "RCLONE_CONFIG_PATH"):
                lines[index] = ""

        for key, raw in updates.items():
            value = str(raw)
            if not re.fullmatch(r"[a-zA-Z_]\w*", key) or any(c in value for c in "\r\n\0"):
                raise ValueError("Invalid setting")
            if key in WRITE_ONLY and not value:
                continue
            if key == "WEB_UI_PASSWORD":
                if not valid_password(value):
                    raise ValueError("Invalid password")
                value = password_hash(value)
            elif key in SECRETS:
                if value.startswith("ENC("):
                    raise ValueError("Reserved secret prefix")
                value = encrypt_value(value)
            elif value:
                value = "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
            line = f"{key}={value}"
            if key in positions:
                lines[positions[key]] = line
            else:
                lines.append(line)
        atomic_write(path, "\n".join(lines) + "\n")


def reset_login():
    """Local operator recovery for existing installations with missing credentials."""
    from getpass import getpass

    from dotenv import dotenv_values
    from app.security import decrypt_value

    if CURRENT.legacy:
        raise SystemExit("Run the migration helper before resetting the web login.")
    CURRENT.check_start()
    path = CURRENT.config
    if not path.is_file():
        raise SystemExit("Use the setup command for a new installation.")
    config = dotenv_values(path, interpolate=False)
    if not config.get("BACKUP_PASSWORD"):
        raise SystemExit("Set the original BACKUP_PASSWORD before resetting an existing login.")
    # Verify the original key before writing encrypted settings during migration.
    for key in SECRETS:
        decrypt_value(config.get(key))
    user = input("Dashboard username: ").strip()
    password = getpass("New password (12 characters minimum): ")
    if not user or not valid_password(password) or password != getpass("Confirm password: "):
        raise SystemExit("Invalid login or password confirmation.")
    update_file(path, {"WEB_UI_USERNAME": user, "WEB_UI_PASSWORD": password})


if __name__ == "__main__":
    reset_login()
