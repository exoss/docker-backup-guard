"""Access checks shared by the dashboard and the local setup command."""
import hashlib
import hmac
import logging
import os
from pathlib import Path
import secrets
from threading import Lock
import time

from app.layout import CURRENT
from app.security import atomic_write, decrypt_value, KEY_FILE

audit = logging.getLogger("guard.access")
TICKET = Path(KEY_FILE).with_name("setup.ticket")
SESSION_SECONDS = 1800
MAX_AGE = 8 * 3600
WINDOW = 300
MAX_FAILURES = 5
_failures = []
_lock = Lock()


def fingerprint(*parts):
    return hashlib.sha256(b"\0".join(p.encode() for p in parts)).hexdigest()


def issue_ticket():
    CURRENT.check_start()
    if CURRENT.previous_install():
        raise SystemExit("Existing backup data. Use the migration helper or reset the login locally.")
    token = secrets.token_urlsafe(32)
    atomic_write(TICKET, fingerprint(token))
    return token


def ticket():
    try:
        if 0 <= time.time() - TICKET.stat().st_mtime < 900:
            return TICKET.read_text().strip()
    except FileNotFoundError:
        pass
    return ""


def allowed(check):
    """Bound verification work across all browser sessions in this UI process."""
    with _lock:
        now = time.monotonic()
        _failures[:] = [stamp for stamp in _failures if now - stamp < WINDOW]
        if len(_failures) >= MAX_FAILURES:
            return False
        if not check():
            _failures.append(now)
            audit.warning("Access denied")
            return False
        _failures.clear()
        audit.info("Access granted")
        return True


def valid_password(password):
    return len(password.strip()) >= 12 and password.casefold() not in {
        "password1234", "123456789012", "administrator", "changeme1234"}


def password_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 600000)
    return f"pbkdf2-sha256:{salt}:{digest.hex()}"


def matches(user, password, expected, stored):
    if not expected or not stored or not hmac.compare_digest(user.encode(), expected.encode()):
        return False
    if stored.startswith("pbkdf2-sha256:"):
        _, salt, digest = stored.split(":")
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 600000)
        return hmac.compare_digest(candidate.hex().encode(), digest.encode())
    # Existing installations may have a Fernet-encrypted web password.
    clear = decrypt_value(stored)
    return valid_password(clear) and hmac.compare_digest(password.encode(), clear.encode())


def current_credentials():
    user = decrypt_value(os.getenv("WEB_UI_USERNAME"))
    stored = os.getenv("WEB_UI_PASSWORD", "")
    return user, stored


def session_valid(state, identity):
    now = time.monotonic()
    if (state.get("identity") == identity
            and 0 <= now - state.get("issued", -MAX_AGE) < MAX_AGE
            and 0 <= now - state.get("active", -SESSION_SECONDS) < SESSION_SECONDS):
        state["active"] = now
        return True
    if "identity" in state:
        state.clear()
    return False


if __name__ == "__main__":
    # Run interactively using compose run --rm. Never print in service logs.
    print(issue_ticket())
