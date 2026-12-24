"""Filesystem planning and crash recovery for a single backup volume."""
import fcntl
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from app.archives import finish_handoff, save_json


def external_link(name, link):
    return Path(os.path.normpath(name.parent / link)).parts[:1] != ("hostfs",)


def exclude_external_links(tree):
    """Remove unsupported links only from the staged tar tree."""
    issues = []

    def on_error(error):
        raise error

    for folder, _, files in tree.walk(on_error=on_error):
        for entry in files:
            path = folder / entry
            name = path.relative_to(tree.parent)
            if path.is_symlink() and external_link(name, os.readlink(path)):
                path.unlink()
                issues.append(f"Excluded external link: {name}")
    return issues


def roots(paths):
    result = []
    for path in sorted(set(map(os.path.normpath, paths))):
        if not any(os.path.commonpath([path, root]) == root for root in result):
            result.append(path)
    return result


def plan_groups(groups, paths):
    """Merge stacks transitively when their source trees overlap."""
    plans = []
    for group in groups.values():
        members = list(group)
        sources = set(p for key in members for p in paths[key])
        for others, other_paths in plans[:]:
            if any(os.path.commonpath([a, b]) in (a, b)
                   for a in sources for b in other_paths):
                plans.remove((others, other_paths))
                members = others + members
                sources.update(other_paths)
        plans.append((members, sources))
    return [members for members, _ in plans]


def copy_path(source, tree, timeout):
    # A stop hook can replace a mount after the initial inventory.
    if os.path.realpath(source) != os.path.normpath(source):
        raise OSError("Mount path changed to a symlink")
    relative = source.removeprefix("/hostfs/").lstrip("/")
    dest = tree / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-aT", "--", source, str(dest)], check=True, timeout=timeout)


def check_space(root, paths):
    reserve = max(0, int(os.getenv("MIN_FREE_MB", "512"))) * 1024**2
    size = 0
    for path in roots(paths):
        if os.path.lexists(path):
            result = subprocess.run(["du", "-sb", "--", path], capture_output=True,
                                    timeout=300, check=True)
            size += int(result.stdout.split()[0])
    if shutil.disk_usage(root).free <= reserve + 3 * size:
        raise RuntimeError("Insufficient disk space")


@dataclass
class Snapshot:
    copied: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    stop_failed: list = field(default_factory=list)
    start_failed: list = field(default_factory=list)

    def issues(self):
        return self.errors + ["stop " + n for n in self.stop_failed] + [
            "restart " + n for n in self.start_failed]


class Job:
    def __init__(self, root, *, rollback=False):
        self.rollback = rollback
        self.root = Path(root)
        self.path = self.root / "active_job.json"
        self.unresolved = []
        self.removed = []

    def __enter__(self):
        self.lock = (self.root / ".backup.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not self.rollback and (self.root / "restore_active.json").exists():
                raise RuntimeError("Live recovery pending")
        except (OSError, RuntimeError):
            self.lock.close()
            raise
        return self

    def __exit__(self, *args):
        self.lock.close()

    def begin(self, kind):
        name = "temp_" + uuid4().hex
        self.data = {"kind": kind, "stage": name, "ids": self.unresolved.copy()}
        save_json(self.path, self.data)
        stage = self.root / name
        stage.mkdir(mode=0o700)
        return stage

    def remember(self, ids):
        self.data["ids"] = sorted(set(self.unresolved).union(ids))
        save_json(self.path, self.data)

    def finish(self):
        name = self.data["stage"]
        if not re.fullmatch(r"temp_[a-f0-9]{32}", name):
            raise ValueError("Invalid staging directory")
        stage = self.root / name
        if stage.exists():
            finish_handoff(self.root, stage)
            finish_handoff(self.root, stage / "portainer")
            shutil.rmtree(stage)
        if not self.data["ids"]:
            self.path.unlink(missing_ok=True)

    def recover(self, client):
        if not self.path.exists():
            return None
        self.data = json.loads(self.path.read_text())
        failed = []
        for cid in self.data["ids"]:
            try:
                container = client.containers.get(cid)
                if container.status != "running":
                    container.start()
            except Exception as exc:
                if getattr(exc, "status_code", None) == 404:
                    self.removed.append(cid)
                else:
                    failed.append(cid)
        self.unresolved = failed
        self.remember([])
        self.finish()
        return self.data["kind"]
