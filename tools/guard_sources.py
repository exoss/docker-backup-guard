"""Reconcile read-only Guard mounts on the local Linux Docker host."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SERVICE = "docker-backup-guard"
VOLUMES = Path("/var/lib/docker/volumes")
EXCLUDED = {"/", "/proc", "/sys", "/dev", "/run", "/tmp", "/var/run", "/var/lib/docker",
            "/etc/localtime", "/etc/timezone", "/var/run/docker.sock"}


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stdin=subprocess.DEVNULL).strip()


def inspect(ids):
    if not ids:
        return []
    template = ('[{{json .Name}},{{json .Mounts}},{{json .State.Running}},'
                '{{json .Image}},{{json (index .Config.Labels "com.docker.compose.project.config_files")}}]')
    return [json.loads(row) for row in docker("inspect", "--type", "container", "-f",
                                             template, *ids).splitlines()]


def discover(allowed, private):
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "label=backup.enable=true").split()
    sources = set()
    for name, mounts, *_ in inspect(ids):
        if not mounts:
            print(f"{name}: no mounts, check whether this label is needed", file=sys.stderr)
        for mount in mounts:
            if mount["Type"] not in ("bind", "volume"):
                continue
            raw = mount["Source"]
            if raw in EXCLUDED or raw.startswith(("/proc/", "/sys/", "/dev/", "/run/")):
                continue
            path = Path(raw)
            if not path.is_absolute() or path.anchor != "/" or path == Path("/"):
                raise ValueError(f"{name}: invalid source: {path}")
            volume = mount["Type"] == "volume"
            if volume and (path.parent.name != mount["Name"] or path.name != "_data"):
                raise ValueError(f"{name}: unsupported volume layout: {path}")
            # Never grant a parent of the Docker state tree or the tree itself.
            data_path = VOLUMES in path.parents and path.relative_to(VOLUMES).parts[1:2] == ("_data",)
            if path in VOLUMES.parents or (VOLUMES.parent in path.parents and not data_path):
                raise ValueError(f"{name}: Docker internal path: {path}")
            if allowed and not volume and not any(root in path.parents for root in allowed):
                raise ValueError(f"{name}: source outside approved directories: {path}")
            if any(p == path or p in path.parents or path in p.parents for p in private):
                raise ValueError(f"{name}: source overlaps Guard storage")
            if (path.resolve(strict=True) != path or "$" in raw or ":" in raw
                    or not (path.is_dir() or path.is_file())):
                raise ValueError(f"{name}: unsupported source: {path}")
            sources.add(path)
    return [{"type": "bind", "source": str(p),
             "target": str(p) if VOLUMES in p.parents else "/hostfs" + str(p),
             "read_only": True, "bind": {"create_host_path": False}}
            for p in sorted(sources) if not sources.intersection(p.parents)]


def reconcile(args):
    base = args.file.resolve(strict=True)
    target = base.with_name("docker-compose.override.yml")
    compose = ["compose", "--env-file", "/dev/null", "-p", args.project, "-f", str(base)]
    config = json.loads(docker(*compose, "config", "--format", "json"))["services"][SERVICE]
    storage = {m["target"]: Path(m["source"]) for m in config["volumes"] if m["type"] == "bind"}
    if "/backups" not in storage:
        raise ValueError("Guard needs a local /backups bind mount")
    if any(t.startswith(("/hostfs", str(VOLUMES))) for t in storage):
        raise ValueError("Remove manual source mounts from the base file first")
    allowed = [p.resolve(strict=True) for p in args.allow_root]
    if Path("/") in allowed:
        raise ValueError("Refusing host root")
    private = [p.resolve() for p in storage.values()]
    private.extend([base, target, base.parent / "migration", base.parent / ".env"])
    mounts = discover(allowed, private)
    content = json.dumps({"services": {SERVICE: {"volumes": mounts}}}, indent=2) + "\n"
    if target.is_symlink() or (target.exists() and not target.read_text().startswith("# guard-sources\n")):
        raise ValueError(f"Refusing to overwrite unmanaged {target}")
    content = "# guard-sources\n" + content
    ids = docker(*compose, "ps", "-q", SERVICE).split()
    current = inspect(ids)
    matches = False
    if current:
        (name, live, running, image, files), = current
        if "/data/compose/" in (files or ""):
            print("Portainer Stack detected. Keep the host base in sync with Stack edits.")
        live_backup = [m["Source"] for m in live if m["Destination"] == "/backups"]
        if live_backup != [str(storage["/backups"])]:
            raise ValueError("Guard backup directory differs from the base file")
        if image != docker("image", "inspect", "-f", "{{.Id}}", config["image"]):
            raise ValueError("Image mismatch, reconcile the deployment before syncing")
        actual = {(m["Source"], m["Destination"], m["RW"]) for m in live
                  if m["Destination"].startswith(("/hostfs", str(VOLUMES)))}
        matches = running and actual == {(m["source"], m["target"], False) for m in mounts}
    print(f"{len(mounts)} sources, live mounts {'match' if matches else 'differ'}")
    if not args.apply:
        return
    if not current and not args.prepare:
        raise ValueError("Guard is stopped, skipping refresh")
    if matches and target.exists() and target.read_text() == content:
        return
    with (storage["/backups"] / ".backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any((storage["/backups"] / f).exists() for f in ("active_job.json", "restore_active.json")):
            raise ValueError("Pending backup or recovery, deferring update")
        if not target.exists() or target.read_text() != content:
            with tempfile.NamedTemporaryFile(dir=base.parent, mode="w", delete=False) as tmp:
                tmp.write(content)
            try:
                docker(*compose, "-f", tmp.name, "config", "-q")
                os.replace(tmp.name, target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        if not matches and not args.prepare:
            if docker(*compose, "ps", "-q", SERVICE).split() != ids:
                raise ValueError("Guard changed while scanning, retry later")
            docker(*compose, "-f", str(target), "up", "-d", "--no-deps", "--no-build",
                   "--pull", "never", SERVICE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-p", "--project", required=True)
    parser.add_argument("-f", "--file", type=Path, default=Path("docker-compose.yml"))
    parser.add_argument("--allow-root", type=Path, action="append", default=[],
                        help="Optionally restrict bind sources to descendants of these directories")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--prepare", action="store_true", help="write only, before first startup")
    try:
        reconcile(parser.parse_args())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
