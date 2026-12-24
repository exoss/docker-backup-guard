"""Opt-in Restic backend. Repository initialization is always explicit."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from app.archives import save_json
from app.recovery import Recovery, digest, space, verify
from app.snapshot import Job


class Restic:
    def __init__(self, engine):
        self.engine = engine
        self.root = Path(engine.backup_root)
        self.host = os.getenv("BACKUP_SOURCE_ID", "")
        if self.host == "default" or not re.fullmatch(r"[a-zA-Z0-9._-]+", self.host) or self.host in (".", ".."):
            raise ValueError("Set a unique BACKUP_SOURCE_ID")
        target = engine._get_rclone_target_path().rstrip("/")
        prefix = target if target.endswith(":") else target + "/"
        self.repository = os.getenv("RESTIC_REPOSITORY") or f"rclone:{prefix}restic/{self.host}"
        if not (self.repository.startswith("rclone:") or Path(self.repository).is_absolute()):
            raise ValueError("Use an rclone repository or absolute directory")
        password = Path(os.environ["RESTIC_PASSWORD_FILE"])
        if not password.is_file() or password.stat().st_size == 0:
            raise ValueError("Missing repository password file")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
        self.env.update(RESTIC_PASSWORD_FILE=str(password.resolve()), RESTIC_REPOSITORY=self.repository,
                        RCLONE_CONFIG=engine.rclone_config, GOMAXPROCS="2", GOMEMLIMIT="384MiB")
        label = hashlib.sha256((self.repository + "/" + self.host).encode()).hexdigest()[:20]
        self.path = self.root / ("restic_" + label + ".json")
        self.state = json.loads(self.path.read_text()) if self.path.is_file() else {"verified": {}}

    def run(self, *args, cwd=None):
        try:
            result = subprocess.run(["restic", *args], env=self.env, cwd=cwd,
                                    capture_output=True, check=True,
                                    timeout=int(os.getenv("RESTIC_TIMEOUT_SECONDS", "10800")))
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Restic " + args[0] + " failed") from exc
        return result.stdout

    def initialize(self):
        with Job(self.root):
            self.run("init")

    def catalog(self):
        snapshots = json.loads(self.run("snapshots", "--json", "--host", self.host, "--tag", "backup-guard"))
        return {s["id"]: s for s in sorted(snapshots or [], key=lambda item: item["time"], reverse=True)
                if s["hostname"] == self.host and "backup-guard" in s["tags"]}

    def probe(self, snapshot, expected=None):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            self.run("restore", snapshot, "--target", tmp, "--include", "/restore_map.json", "--verify")
            path = Path(tmp) / "restore_map.json"
            meta = json.loads(path.read_text())
            if meta["schema"] != 1 or meta["source"] != self.host or (expected and digest(path) != expected):
                raise ValueError("Restic sample mismatch")
            return meta

    def backup(self, stage, scope, partial):
        tags = "backup-guard," + scope + (",partial" if partial else ",complete")
        raw = self.run("backup", "--json", "--quiet", "--host", self.host, "--tag", tags,
                       "--group-by", "host,tags", "hostfs", "restore_map.json", "files.jsonl",
                       cwd=stage)
        summary = next(row for row in map(json.loads, raw.splitlines()) if row["message_type"] == "summary")
        snapshot = summary["snapshot_id"]
        if not re.fullmatch("[0-9a-f]{64}", snapshot):
            raise ValueError("Missing snapshot ID")
        meta = self.probe(snapshot, digest(stage / "restore_map.json"))
        if not partial and meta["capture"] == "complete":
            self.state["verified"][snapshot] = {"scope": scope, "time": time.time()}
            save_json(self.path, self.state)
            last = self.state.get("cleaned", {}).get(scope, 0)
            if time.time() - last >= 7 * 86400 or not self.state.get("checked"):
                self.maintenance(scope, snapshot)
        return summary

    def check_if_due(self):
        # Caller holds the same lock as backup and restore. Idle checks never prune.
        verified = self.state["verified"]
        if not verified or time.time() - self.state.get("checked", 0) < 7 * 86400:
            return
        latest = max(verified, key=lambda sid: verified[sid]["time"])
        self.maintenance(None, latest)

    def maintenance(self, scope, snapshot):
        self.state["checked"] = 0
        save_json(self.path, self.state)
        try:
            self.run("check")
            sample = self.probe(snapshot)
            if sample["capture"] != "complete":
                raise ValueError("Incomplete sample")
            if scope is not None:
                self.expire(scope, snapshot)
                self.state.setdefault("cleaned", {})[scope] = time.time()
        except Exception:
            self.engine._notify("Restic check", "failed")
            raise
        self.state["checked"] = time.time()
        save_json(self.path, self.state)
        self.engine._notify("Restic check + sample restore", "success")

    def expire(self, scope, snapshot):
        days = int(os.getenv("RETENTION_DAYS", "7"))
        keep = max(1, int(os.getenv("MIN_KEEP_BACKUPS", "2")))
        if days <= 0:
            return
        ledger = self.state["verified"]
        eligible = [(ledger[sid]["time"], sid) for sid, remote in self.catalog().items()
                    if sid in ledger and ledger[sid]["scope"] == scope
                    and {scope, "complete"}.issubset(remote["tags"]) and "partial" not in remote["tags"]]
        eligible.sort(reverse=True)
        if not eligible or eligible[0][1] != snapshot:
            return
        expired = [sid for created, sid in eligible[keep:] if created < time.time() - days * 86400]
        if expired:
            self.run("forget", "--prune", *expired)
            for sid in expired:
                del ledger[sid]
            save_json(self.path, self.state)

    def restore(self, reader, snapshot):
        with Job(self.root) as job:
            if job.path.exists() or not re.fullmatch("[0-9a-f]{64}", snapshot):
                raise ValueError("Invalid snapshot or active job")
            entry = self.catalog()[snapshot]
            reader.workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
            size = json.loads(self.run("stats", "--json", snapshot))["total_size"]
            space(reader.workspace, size)
            with tempfile.TemporaryDirectory(dir=reader.workspace) as work:
                output = Path(work) / "out"
                output.mkdir(mode=0o700)
                self.run("restore", snapshot, "--target", str(output), "--verify")
                verify(output)
                prefix = "Partial_" if "partial" in entry["tags"] else ""
                return reader.finish(output, prefix + snapshot, "restic")


def main():
    from app.engine import BackupEngine
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "list", "restore", "check"))
    parser.add_argument("--snapshot")
    args = parser.parse_args()
    engine = BackupEngine()
    store = Restic(engine)
    if args.action == "init":
        store.initialize()
    elif args.action == "list":
        for key, entry in store.catalog().items():
            print(key, entry["time"], entry["tags"])
    elif args.action == "restore":
        print(store.restore(Recovery(engine), args.snapshot or ""))
    else:
        with Job(store.root):
            store.run("check")
            store.probe(args.snapshot or next(iter(store.catalog())))
            print("Repository and sample restore verified")


if __name__ == "__main__":
    main()
