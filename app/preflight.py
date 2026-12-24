"""Fail before starting either process if a previous installation is incomplete."""
import os
import sys

from dotenv import dotenv_values

from app.layout import CURRENT
from app.security import SecretError, decrypt_value


def check(layout):
    layout.check_start()
    if not layout.config.is_file():
        return
    config = dotenv_values(layout.config, interpolate=layout.legacy)
    if layout.legacy:
        if "BACKUP_PASSWORD" not in config and os.getenv("BACKUP_PASSWORD"):
            config["BACKUP_PASSWORD"] = os.environ["BACKUP_PASSWORD"]
        print("v1.3 compatibility mode. Settings are read-only. See the migration guide.", flush=True)
        if config.get("RCLONE_CONFIG_PATH", "") not in ("", "/app/rclone.conf",
                                                       "/app/rclone.conf/rclone.conf"):
            raise RuntimeError("Custom rclone path. Map the original file with the migration helper.")
    if layout.previous_install() and not config.get("BACKUP_PASSWORD"):
        raise RuntimeError("Existing installation without a backup password. Restore the original config.")
    for name in ("BACKUP_PASSWORD", "PORTAINER_TOKEN", "GOTIFY_TOKEN", "HEARTBEAT_URL", "HEALTHCHECK_URL"):
        decrypt_value(config.get(name))


if __name__ == "__main__":
    try:
        check(CURRENT)
    except SecretError:
        sys.exit("Cannot read saved settings. Restore the original encryption key before continuing.")
    except RuntimeError as exc:
        sys.exit(str(exc))
