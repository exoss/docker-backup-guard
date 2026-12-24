"""Disk-backed upload queue. Callers hold the backup lock throughout."""
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path


def save_json(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        try:
            json.dump(data, out)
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


def digests(path):
    hashes = [hashlib.new(name) for name in ("sha256", "sha1", "md5")]
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            for digest in hashes:
                digest.update(block)
    return {digest.name: digest.hexdigest() for digest in hashes}


def finish_handoff(root, stage):
    """Complete an interrupted move before staging can be discarded."""
    marker = stage / ".ready.json"
    if not marker.exists():
        return
    record = json.loads(marker.read_text())
    name = record.pop("name")
    if Path(name).name != name or not name.endswith(".7z"):
        raise ValueError("Invalid archive handoff")
    index = root / "archive_index.json"
    entries = json.loads(index.read_text()) if index.exists() else {}
    source = stage / name
    dest = root / name
    if name not in entries:
        record["hashes"] = digests(source)
        entries[name] = record
        save_json(index, entries)
    if source.exists():
        if dest.exists():
            raise FileExistsError(name)
        source.replace(dest)
    if not dest.is_file():
        raise FileNotFoundError(name)
    marker.unlink()


class ArchiveStore:
    def __init__(self, root, target, run, log):
        self.root = Path(root)
        self.target = target
        self.run = run
        self.log = log
        self.timeout = max(1, int(os.getenv("RCLONE_TIMEOUT_SECONDS", "10800")))
        self.path = self.root / "archive_index.json"
        self.entries = json.loads(self.path.read_text()) if self.path.exists() else {}
        for name, item in self.entries.items():
            if Path(name).name != name or not name.endswith(".7z") or ":" in name:
                raise ValueError("Invalid archive index")
            if item["state"] not in ("pending", "verified"):
                raise ValueError("Invalid archive state")

    def remote(self, name):
        return self.target + ("" if self.target.endswith((":", "/")) else "/") + name

    def matches(self, name, item):
        remote = self.remote(name)
        result = self.run(["lsjson", "--stat", "--hash", remote], timeout=self.timeout)
        if not result or result.returncode:
            return False
        info = json.loads(result.stdout)
        if info.get("IsDir") or info.get("Size") != item["size"]:
            return False
        hashes = {k.lower().replace("-", ""): v.lower()
                  for k, v in (info.get("Hashes") or {}).items() if v}
        common = hashes.keys() & item["hashes"].keys()
        if common:
            return all(hashes[key] == item["hashes"][key] for key in common)
        # Stream through rclone without keeping another local archive.
        result = self.run(["hashsum", "sha256", "--download", remote], timeout=self.timeout)
        return bool(result and not result.returncode and
                    result.stdout.split()[:1] == [item["hashes"]["sha256"]])

    def publish(self, file, kind, partial):
        item = dict(kind=kind, partial=partial, target=self.target,
                    created=time.time(), size=file.stat().st_size, state="pending")
        if file.parent == self.root:
            self.entries[file.name] = dict(item, hashes=digests(file))
            save_json(self.path, self.entries)
        else:
            with file.open("rb") as stream:
                os.fsync(stream.fileno())
            save_json(file.parent / ".ready.json", dict(item, name=file.name))
            finish_handoff(self.root, file.parent)
            self.entries = json.loads(self.path.read_text())
        return self.upload(file.name)

    def upload(self, name):
        item = self.entries[name]
        file = self.root / name
        result = self.run(["copyto", str(file), self.remote(name), "--ignore-times", "-v"],
                          timeout=self.timeout)
        if not result or result.returncode or not self.matches(name, item):
            self.log(f"Upload or verification failed: {name}", "ERROR")
            return False
        item["state"] = "verified"
        save_json(self.path, self.entries)
        file.unlink(missing_ok=True)
        return True

    def retry(self):
        failed = []
        for name, item in self.entries.items():
            if item["state"] != "pending":
                continue
            file = self.root / name
            if (item["target"] != self.target or not file.is_file()
                    or digests(file) != item["hashes"] or not self.upload(name)):
                failed.append(name)
        return failed

    def _confirmed_absent(self, name):
        # A previous delete may have succeeded before the index could be saved.
        listing = self.run(["lsjson", self.remote("")], timeout=self.timeout)
        if not listing or listing.returncode:
            return False
        items = json.loads(listing.stdout)
        return isinstance(items, list) and all(item["Name"] != name for item in items)

    def prune(self, kind):
        days = int(os.getenv("RETENTION_DAYS", "7"))
        keep = max(1, int(os.getenv("MIN_KEEP_BACKUPS", "2")))
        if days <= 0:
            return
        eligible = [(item["created"], name) for name, item in self.entries.items()
                    if item["target"] == self.target and item["kind"] == kind
                    and not item["partial"] and item["state"] == "verified"]
        newest = sorted(eligible, reverse=True)
        cutoff = time.time() - days * 86400
        expired = [name for created, name in newest[keep:] if created < cutoff]
        if not expired:
            return
        for _, name in newest[:keep]:
            if not self.matches(name, self.entries[name]):
                raise RuntimeError("Retention suspended: protected archive not verified")
        for name in expired:
            result = self.run(["deletefile", self.remote(name)], timeout=self.timeout)
            # rclone exit 4 can also indicate a directory, so confirm by listing.
            if not result or result.returncode not in (0, 4):
                raise RuntimeError("Remote cleanup failed")
            if result.returncode == 4 and not self._confirmed_absent(name):
                raise RuntimeError("Remote cleanup failed")
            del self.entries[name]
            save_json(self.path, self.entries)
