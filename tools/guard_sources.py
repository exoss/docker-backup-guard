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
    result = subprocess.run(["docker", *args], text=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=100)
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
        if "is not set" in result.stderr and "blank string" in result.stderr:
            raise ValueError("Resolve Compose variables in the host base before syncing")
    result.check_returncode()
    return result.stdout.strip()


def inspect(ids):
    if not ids:
        return []
    template = ('[{{json .Name}},{{json .Mounts}},{{json .State.Running}},'
                '{{json .Image}},{{json (index .Config.Labels "com.docker.compose.project.config_files")}}]')
    return [json.loads(row) for row in docker("inspect", "--type", "container", "-f",
                                             template, *ids).splitlines()]


def validate_source(name, mount, allowed, private):
    raw = mount["Source"]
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
    return path


def discover(allowed, private, errors=None):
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
            try:
                sources.add(validate_source(name, mount, allowed, private))
            except (OSError, ValueError) as error:
                if errors is None:
                    raise
                errors.append(str(error))
                print(f"Skipping unavailable source for {name}: {error}", file=sys.stderr)
    return [{"type": "bind", "source": str(p),
             "target": str(p) if VOLUMES in p.parents else "/hostfs" + str(p),
             "read_only": True, "bind": {"create_host_path": False}}
            for p in sorted(sources) if not sources.intersection(p.parents)]


def same_files(container, mounts):
    if not mounts:
        return True
    targets = [m["target"] for m in mounts]
    live = docker("exec", container, "stat", "-c", "%d:%i", "--", *targets).splitlines()
    host = [os.stat(m["source"]) for m in mounts]
    return live == [f"{st.st_dev}:{st.st_ino}" for st in host]


def write_atomic(path, content, compose=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        tmp.write(content)
    try:
        if compose:
            docker(*compose, "-f", tmp.name, "config", "-q")
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def activate(compose, target):
    files = ["-f", str(target)] if target.exists() else []
    docker(*compose, *files, "up", "-d", "--no-deps", "--no-build", "--force-recreate",
           "--wait", "--wait-timeout", "75", "--pull", "never", SERVICE)


def rollback(compose, target, pending):
    previous = json.loads(pending.read_text())
    if previous is None:
        target.unlink(missing_ok=True)
    else:
        write_atomic(target, previous, compose)
    activate(compose, target)
    pending.unlink()


def reconcile(args):
    errors = []
    refresh(args, errors)
    if errors:
        raise ValueError(f"{len(errors)} unavailable sources, check the service log")


def refresh(args, errors):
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
    pending = base.with_name(".guard-sources.pending")
    private.append(pending)
    mounts = discover(allowed, private, None if args.prepare else errors)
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
        live_backup = [str(Path(m["Source"]).resolve()) for m in live if m["Destination"] == "/backups"]
        if live_backup != [str(storage["/backups"].resolve())]:
            raise ValueError("Guard backup directory differs from the base file")
        if image != docker("image", "inspect", "-f", "{{.Id}}", config["image"]):
            raise ValueError("Image mismatch, reconcile the deployment before syncing")
        actual = {(m["Source"], m["Destination"], m["RW"]) for m in live
                  if m["Destination"].startswith(("/hostfs", str(VOLUMES)))}
        matches = running and actual == {(m["source"], m["target"], False) for m in mounts}
        if matches and not args.prepare:
            matches = same_files(ids[0], mounts)
    print(f"{len(mounts)} sources, live mounts {'match' if matches else 'differ'}")
    if not args.apply:
        return
    if not current and not args.prepare and not pending.exists():
        print("Guard is stopped, skipping refresh")
        return
    if matches and not pending.exists() and target.exists() and target.read_text() == content:
        return
    with (storage["/backups"] / ".backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any((storage["/backups"] / f).exists() for f in ("active_job.json", "restore_active.json")):
            raise ValueError("Pending backup or recovery, deferring update")
        if docker(*compose, "ps", "-q", SERVICE).split() != ids:
            raise ValueError("Guard changed while scanning, retry later")
        if pending.exists():
            if args.prepare:
                raise ValueError("Resolve the interrupted source refresh before preparing")
            # A failed rollback may reference a source that no longer exists.
            # Retry the freshly discovered set and keep the marker until healthy.
            write_atomic(target, content, compose)
            activate(compose, target)
            pending.unlink()
            return
        previous = target.read_text() if target.exists() else None
        if matches or args.prepare:
            write_atomic(target, content, compose)
            return
        write_atomic(pending, json.dumps(previous))
        try:
            write_atomic(target, content, compose)
        except Exception:
            pending.unlink()
            raise
        try:
            activate(compose, target)
        except Exception:
            print("Refresh failed, restoring previous mounts", file=sys.stderr)
            rollback(compose, target, pending)
            raise
        pending.unlink()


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
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
