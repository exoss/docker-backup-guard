"""One-shot operator helper. The dashboard never receives writable host mounts."""
import argparse
import hashlib
import itertools
import json
import os
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from app.archives import save_json
from app.recovery import digest, records, relative, space, verify
from app.snapshot import Job


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def move(src, dest):
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    src.rename(dest)
    fd = os.open(dest.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def differences(source, target):
    """Bound the preview, including its memory use, for large volumes."""
    for folder, other, action in ((source, target, "add"), (target, source, "remove")):
        for path in folder.rglob("*"):
            name = path.relative_to(folder)
            peer = other / name
            if peer.parent.resolve() != peer.parent:
                raise ValueError("Linked target parent")
            if not os.path.lexists(peer):
                yield [action, str(name)]
            elif action == "add":
                a, b = path.lstat(), peer.lstat()
                if ((a.st_mode, a.st_uid, a.st_gid, a.st_size, a.st_mtime_ns) !=
                        (b.st_mode, b.st_uid, b.st_gid, b.st_size, b.st_mtime_ns)):
                    yield ["replace", str(name)]


def tree_hash(folder):
    h = hashlib.sha256()
    for item in records(folder):
        item["path"] = item["path"].split("/", 1)[1]
        if "link_group" in item:
            item["link_group"] = item["link_group"].split("/", 1)[1]
        h.update(json.dumps(item, sort_keys=True).encode())
    return h.hexdigest()


class LiveRestore:
    def __init__(self, root, client, config, targets=Path("/targets")):
        self.root, self.client, self.config, self.targets = Path(root), client, config, targets
        self.journal = self.root / "restore_active.json"

    def destination(self, host):
        if not host.startswith("/") or len(relative(host[1:]).parts) < 2:
            raise ValueError("A dedicated target directory is required")
        path = self.targets / host[1:]
        if path.resolve() != path or not path.parent.is_dir() or path.is_mount():
            raise ValueError("Mount the parent under /targets")
        return path

    def inventory(self):
        active, covered = [], set()
        targets = set(self.config["mounts"].values())
        for c in self.client.containers.list(all=True):
            if c.id.startswith(os.getenv("HOSTNAME", "unknown-helper")):
                continue
            affected = False
            for mount in c.attrs["Mounts"]:
                source = mount.get("Source")
                if not source or mount.get("Type") not in ("volume", "bind"):
                    continue
                for target in targets:
                    if source == target:
                        covered.add(target)
                    if Path(source).is_relative_to(target):
                        affected = True
                    elif Path(target).is_relative_to(source) and mount.get("RW", True):
                        raise ValueError("A writable ancestor is mounted by " + c.name)
            if affected:
                if c.status == "running":
                    active.append((c.name, c.id))
                elif c.status not in ("created", "exited"):
                    raise ValueError("Unexpected container state")
        if covered != targets:
            raise ValueError("Each target must match a Docker mount")
        order = self.config.get("start_order", [])
        return sorted(active, key=lambda pair: (order.index(pair[0]) if pair[0] in order
                                                else len(order), pair[0]))

    def target_state(self, host):
        dest = self.destination(host)
        info = dest.stat()
        return dict(target_inode=[info.st_dev, info.st_ino], target_hash=tree_hash(dest),
                    target_metadata=[info.st_mode, info.st_uid, info.st_gid, info.st_mtime_ns])

    def preview(self, result):
        meta = verify(result)
        info = json.loads((result / "result.json").read_text())
        if meta["capture"] != "complete" or meta["issues"] or info["name"].startswith("Partial_"):
            raise ValueError("Incomplete backup")
        allowed = {m["source"]: m for m in meta["mounts"]}
        if not self.config["mounts"]:
            raise ValueError("Empty plan")
        changes = []
        for source, host in self.config["mounts"].items():
            if source not in allowed or allowed[source]["archive_path"] != "hostfs" + source:
                raise ValueError("No matching mount")
            src = result / relative(allowed[source]["archive_path"])
            dest = self.destination(host)
            if not src.is_dir() or src.resolve() != src or not dest.is_dir():
                raise ValueError("Expected existing directory mounts")
            if any(os.path.commonpath([host, row["host"]]) in (host, row["host"]) for row in changes):
                raise ValueError("Overlapping targets")
            for link in src.rglob("*"):
                if link.is_symlink() and (os.path.isabs(os.readlink(link)) or
                                          not link.resolve().is_relative_to(src)):
                    raise ValueError("Link leaves mount")
            size = int(subprocess.check_output(["du", "-sb", "--", str(src)]).split()[0])
            space(dest.parent, size)
            changes.append(dict(source=source, host=host, bytes=size,
                                **self.target_state(host)))
        plan = dict(result=result.name, archive=info["name"], map=digest(result / "restore_map.json"),
                    changes=changes, restart=self.inventory(), config=fingerprint(self.config))
        plan["confirm"] = fingerprint(plan)[:16]
        for row in changes:
            source = result / "hostfs" / row["source"][1:]
            target = self.destination(row["host"])
            row["sample"] = list(itertools.islice(differences(source, target), 50))
        return plan

    def paths(self, row, run):
        dest = self.destination(row["host"])
        return (dest, dest.with_name(f".{dest.name}.{run}.new"),
                dest.with_name(f".{dest.name}.{run}.old"))

    def stop(self, data):
        for _, cid in reversed(data["restart"]):
            c = self.client.containers.get(cid)
            if c.status == "running":
                c.stop(timeout=30)
            elif c.status not in ("created", "exited"):
                raise RuntimeError("Cannot quiesce container")

    def start(self, data):
        for _, cid in data["restart"]:
            c = self.client.containers.get(cid)
            if c.status != "running":
                c.start()

    def check(self, data):
        deadline = time.monotonic() + int(self.config.get("health_timeout", 90))
        while True:
            pending = False
            for _, cid in data["restart"]:
                c = self.client.containers.get(cid)
                health = c.attrs.get("State", {}).get("Health", {}).get("Status")
                if c.status != "running" or health == "unhealthy":
                    raise RuntimeError("Service failed")
                pending |= health is not None and health != "healthy"
            if not pending:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Service health timeout")
            time.sleep(2)

    def complete(self, data, status):
        data.update(status=status, finished=time.time())
        save_json(self.journal, data)
        save_json(self.root / ("restore_" + data["run"] + ".json"), data)
        self.journal.unlink()

    def rollback(self, data):
        if data["status"] in ("applied", "rolled_back"):
            self.complete(data, data["status"])
            return
        if data["status"] != "preparing":
            self.stop(data)
            for row in reversed(data["changes"]):
                dest, new, old = self.paths(row, data["run"])
                if old.exists():
                    if dest.exists():
                        move(dest, new)
                    move(old, dest)
                if [dest.stat().st_dev, dest.stat().st_ino] != row["target_inode"]:
                    raise RuntimeError("Original directory unavailable")
            try:
                self.start(data)
                self.check(data)
            except Exception:
                self.stop(data)
                raise
        self.complete(data, "rolled_back")

    def resume(self):
        with Job(self.root, rollback=True):
            data = json.loads(self.journal.read_text())
            if data["config"] != fingerprint(self.config) or not re.fullmatch("[a-f0-9]{32}", data["run"]):
                raise ValueError("Use original configuration")
            self.rollback(data)

    def apply(self, result, confirm):
        with Job(self.root) as job:
            data = self.preview(result)
            if job.path.exists() or data["confirm"] != confirm:
                raise ValueError("Plan changed or backup recovery pending")
            data.update(run=uuid4().hex, status="preparing")
            save_json(self.journal, data)
            try:
                for row in data["changes"]:
                    dest, new, old = self.paths(row, data["run"])
                    src = result / "hostfs" / row["source"][1:]
                    if os.path.lexists(old) or os.path.lexists(new):
                        raise ValueError("Reserved path occupied")
                    subprocess.run(["cp", "-aT", "--", str(src), str(new)], check=True)
                    if tree_hash(src) != tree_hash(new):
                        raise ValueError("Staged copy mismatch")
                if self.preview(result)["confirm"] != confirm:
                    raise ValueError("Plan changed")
                data["status"] = "switching"
                save_json(self.journal, data)
                self.stop(data)
                # Shutdown can flush new writes. Check every mount before the first swap.
                for row in data["changes"]:
                    state = self.target_state(row["host"])
                    if any(row[key] != value for key, value in state.items()):
                        raise ValueError("Plan changed during shutdown")
                for row in data["changes"]:
                    dest, new, old = self.paths(row, data["run"])
                    move(dest, old)
                    move(new, dest)
                self.start(data)
                self.check(data)
                self.complete(data, "applied")
                return data
            except Exception:
                self.rollback(data)
                raise


def main():
    import docker
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "apply", "resume"))
    parser.add_argument("--result")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    helper = LiveRestore(Path("/backups"), docker.from_env(),
                         json.loads(Path("/etc/restore.json").read_text()))
    if args.action == "resume":
        return helper.resume()
    if args.action == "apply" and helper.journal.exists():
        helper.resume()
        raise SystemExit("Recovered previous job. Preview again before applying.")
    if not re.fullmatch("[a-f0-9]{32}", args.result or ""):
        parser.error("Supply --result with the recovered directory ID")
    result = Path(os.getenv("RECOVERY_ROOT", "/backups/recovery")) / args.result
    if args.action == "preview":
        with Job(helper.root):
            print(json.dumps(helper.preview(result), indent=2))
    else:
        print(json.dumps(helper.apply(result, args.confirm), indent=2))


if __name__ == "__main__":
    main()
