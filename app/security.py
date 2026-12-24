import os
import tempfile
from pathlib import Path
from functools import lru_cache
from cryptography.fernet import Fernet

from app.layout import CURRENT

# Store key in a persistent location (e.g., mapped volume)
KEY_FILE = str(CURRENT.key)

class SecretError(RuntimeError):
    """A configured secret cannot be safely read or stored."""


def _get_key(create=True):
    """Loads or creates the encryption key."""
    try:
        with open(KEY_FILE, "rb") as f:
            return f.read()
    except FileNotFoundError:
        if not create or CURRENT.legacy:
            raise SecretError("Missing encryption key") from None
    except Exception as e:
        print(f"Error reading encryption key from {KEY_FILE}: {e}")
        raise RuntimeError(f"Failed to read existing encryption key: {e}")
    
    # Generate new key
    key = Fernet.generate_key()
    try:
        os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
        with open(KEY_FILE, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write(key)
    except FileExistsError:
        return _get_key(create=False)
    except OSError as exc:
        raise SecretError("Cannot persist key") from exc
    return key

@lru_cache(maxsize=1)
def _get_fernet(key):
    """Returns a cached Fernet instance for the given key."""
    return Fernet(key)

def encrypt_value(value):
    """Encrypts a string value."""
    if not value:
        return ""
    # If already encrypted, don't double encrypt
    if value.startswith("ENC("):
        return value
        
    try:
        f = _get_fernet(_get_key())
        token = f.encrypt(value.encode()).decode()
        return f"ENC({token})"
    except Exception as exc:
        raise SecretError("Encryption failed") from exc


def decrypt_value(value):
    if not value or not value.startswith("ENC("):
        return value or ""
    try:
        if not value.endswith(")"):
            raise ValueError
        return _get_fernet(_get_key(create=False)).decrypt(value[4:-1].encode()).decode()
    except Exception as exc:
        raise SecretError("Decryption failed") from exc


def atomic_write(path, text):
    """Replace only a completed private file on the same filesystem."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as out:
        try:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(out.name).unlink(missing_ok=True)
