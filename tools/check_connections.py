"""Run via python - in the target application image, without the scheduler."""
import os
import socket
import ssl
import subprocess
import sys
from urllib.parse import urlsplit

from app.api_handlers import APIHandler
from app.layout import CURRENT


def check():
    CURRENT.check_start()
    api = APIHandler()
    if not api.verify_ssl:
        sys.exit("Enable VERIFY_SSL and verify the configured certificates.")
    for name in ("portainer", "gotify"):
        url = getattr(api, name + "_url")
        token = getattr(api, name + "_token")
        if not url and not token:
            continue
        if not (url and token and urlsplit(url).scheme == "https"):
            sys.exit(f"Configure HTTPS and a token for {name}.")
        if name == "gotify":
            # Never send a message during migration.
            endpoint = urlsplit(url)
            with socket.create_connection((endpoint.hostname, endpoint.port or 443), timeout=5) as conn:
                with ssl.create_default_context().wrap_socket(conn, server_hostname=endpoint.hostname):
                    print("Gotify TLS OK")
        elif api.test_portainer_connection(url, token, verify_ssl=True) is None:
            sys.exit("Check Portainer DNS, TLS certificate, endpoint and token.")
        else:
            print("Portainer OK")
    remote = os.getenv("RCLONE_REMOTE_NAME", "remote")
    folder = os.getenv("RCLONE_DESTINATION", "backups").strip()
    result = subprocess.run(["rclone", "lsf", "--config", str(CURRENT.rclone),
                             "--max-depth", "1", "--retries", "1", f"{remote}:{folder}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    if result.returncode:
        sys.exit("Cannot list the configured backup destination.")
    print("Remote listing OK")


if __name__ == "__main__":
    try:
        check()
    except Exception as error:
        sys.exit(f"Connection check failed ({type(error).__name__})")
