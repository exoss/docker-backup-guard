"""Read-only archive sources and private, verified recovery workspaces."""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from uuid import uuid4

from app.archives import save_json
from app.snapshot import Job, external_link


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def records(tree):
    """Stable order, one file at a time. Never follow links while walking."""
    hardlinks = {}

    def walk(folder):
        for path in sorted(folder.iterdir()):
            s = path.lstat()
            name = path.relative_to(tree.parent).as_posix()
            record = dict(path=name, mode=s.st_mode, uid=s.st_uid, gid=s.st_gid,
                          mtime_ns=s.st_mtime_ns)
            if stat.S_ISREG(s.st_mode):
                record.update(size=s.st_size, sha256=digest(path))
                if s.st_nlink > 1:
                    record["link_group"] = hardlinks.setdefault((s.st_dev, s.st_ino), name)
            elif stat.S_ISLNK(s.st_mode):
                record["link"] = os.readlink(path)
            elif not stat.S_ISDIR(s.st_mode):
                raise ValueError("Unsupported file type")
            yield record
            if stat.S_ISDIR(s.st_mode):
                yield from walk(path)
    yield from walk(tree)


def write_map(stage, containers, copied, issues, scope, *, omissions=()):
    mounts = {}
    for c in containers:
        for mount in c.attrs.get("Mounts", []):
            if mount.get("Type") not in ("volume", "bind"):
                continue
            src = os.path.normpath(mount["Source"])
            resolved = src if src.startswith("/var/lib/docker/volumes/") else "/hostfs" + src
            if not any(Path(resolved).is_relative_to(root) for root in copied):
                continue
            # A copied ancestor need not contain an excluded child mount.
            staged = stage / "hostfs" / src.lstrip("/")
            if staged.resolve() != staged.absolute() or not staged.exists():
                continue
            item = mounts.setdefault(src, dict(source=src, type=mount["Type"],
                volume=mount.get("Name"), driver=mount.get("Driver"),
                archive_path="hostfs" + src, consumers=[]))
            item["consumers"].append(dict(project=c.labels.get("com.docker.compose.project"),
                service=c.labels.get("com.docker.compose.service") or c.name,
                destination=mount["Destination"]))
    with (stage / "files.jsonl").open("w") as stream:
        for row in records(stage / "hostfs"):
            stream.write(json.dumps(row) + "\n")
    save_json(stage / "restore_map.json", dict(schema=1, run_id=uuid4().hex,
        source=os.getenv("BACKUP_SOURCE_ID", "default"), scope=scope,
        created_utc=datetime.now(timezone.utc).isoformat(), issues=issues, omissions=omissions,
        capture="partial" if issues else "complete", mounts=list(mounts.values()),
        manifest_sha256=digest(stage / "files.jsonl")))


def live_eligible(meta, name):
    return (meta["capture"] == "complete" and not meta["issues"] and not meta.get("omissions")
            and not name.startswith("Partial_"))


def verify(stage):
    meta = json.loads((stage / "restore_map.json").read_text())
    manifest = stage / "files.jsonl"
    if meta["schema"] != 1 or meta["manifest_sha256"] != digest(manifest):
        raise ValueError("Invalid manifest")
    for mount in meta["mounts"]:
        if relative(mount["archive_path"], posix=True).parts[0] != "hostfs":
            raise ValueError("Invalid mount path")
    with manifest.open() as stream:
        for expected, actual in zip_longest(map(json.loads, stream), records(stage / "hostfs")):
            if expected != actual:
                raise ValueError("Restored file mismatch")
    return meta


def space(folder, needed):
    reserve = max(0, int(os.getenv("MIN_FREE_MB", "512"))) * 1024**2
    if needed < 0 or shutil.disk_usage(folder).free < needed + reserve:
        raise ValueError("Insufficient recovery space")


def relative(name, *, posix=False):
    # Linux tar and local paths treat a backslash as a literal character.
    if not name or (not posix and "\\" in name) or any(x in ("", ".", "..") for x in name.split("/")):
        raise ValueError("Invalid path")
    return Path(name)


def check_tar(path, *, extracting=True, partial_legacy=False):
    omitted = []
    seen, links = set(), set()
    total = 0
    with tarfile.open(path, "r:") as archive:
        for member in archive:
            name = relative(member.name, posix=True)
            if name in seen:
                raise ValueError("Duplicate path")
            if name.parts[0] != "hostfs":
                if member.name not in ("restore_map.json", "files.jsonl") or not member.isfile():
                    raise ValueError("Invalid metadata")
            elif len(name.parts) == 1 and not member.isdir():
                raise ValueError("Invalid root")
            if member.issym() or member.isfifo():
                if member.isfifo() or external_link(name, member.linkname):
                    if not (extracting and partial_legacy):
                        raise ValueError("Unsupported FIFO" if member.isfifo() else "External link")
                    omitted.append(member.name)
                links.add(name)
            elif member.islnk():
                target = relative(member.linkname, posix=True)
                if target not in seen or target in links or target.parts[0] != "hostfs":
                    raise ValueError("Invalid hardlink")
            elif not (member.isdir() or member.isfile()):
                raise ValueError("Unsupported member")
            seen.add(name)
            total += member.size
    if any(parent in links for name in seen for parent in name.parents):
        raise ValueError("Linked parent")
    if not any(p.parts[0] == "hostfs" for p in seen):
        raise ValueError("Missing tree")
    if omitted and (Path("restore_map.json") in seen or Path("files.jsonl") in seen):
        raise ValueError("Cannot skip entries in a mapped backup")
    if extracting:
        space(path.parent, total)
    return omitted


def unpack(file, out, password, *, partial_legacy=False):
    if not password or "\n" in password or "\r" in password:
        raise ValueError("Password required")

    def seven(*args, output=subprocess.PIPE):
        return subprocess.run(["7z", *args], input=(password + "\n").encode(),
                              stdout=output, stderr=subprocess.PIPE, timeout=3600,
                              check=True).stdout

    listing = seven("l", "-ba", "-slt", str(file)).decode()
    members = {}
    for block in listing.split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if "Path" in fields:
            name = fields["Path"]
            relative(name)
            if name in members:
                raise ValueError("Duplicate member")
            members[name] = fields
    if not members:
        raise ValueError("Empty archive")
    space(out, sum(int(m["Size"]) for m in members.values()))
    seven("t", str(file), output=subprocess.DEVNULL)
    for name, info in members.items():
        dest = out / name
        if name != "hostfs.tar" and relative(name).parts[0] != "hostfs":
            if len(members) != 1 or "/" in name or not name.endswith((".tar.gz", ".tar", ".bin")):
                raise ValueError("Unknown format")
        if info.get("Attributes", "").startswith("D"):
            dest.mkdir(parents=True, exist_ok=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            seven("x", "-so", "-spd", str(file), name, output=stream)
        if dest.stat().st_size != int(info["Size"]):
            raise ValueError("Size mismatch")
    if "hostfs.tar" in members:
        if len(members) != 1:
            raise ValueError("Ambiguous archive")
        tar = out / "hostfs.tar"
        omitted = check_tar(tar, partial_legacy=partial_legacy)
        exclusions = [f"--exclude={name}" for name in omitted]
        subprocess.run(["tar", "--numeric-owner", "--xattrs", "--acls", "--no-wildcards",
                        "--anchored", *exclusions, "-xpf", str(tar)],
                       cwd=out, check=True, timeout=3600, stderr=subprocess.PIPE)
        tar.unlink()
        if omitted:
            if any(os.path.lexists(out / name) for name in omitted):
                raise ValueError("Unexpected extracted entry")
            save_json(out / "omissions.json", omitted)
            return "partial_legacy"
        if (out / "restore_map.json").exists() or (out / "files.jsonl").exists():
            verify(out)
            return "mapped"
        return "tar"
    if (out / "hostfs").is_dir():
        return "legacy"
    with tarfile.open(out / next(iter(members))) as archive:
        if not archive.next():
            raise ValueError("Empty export")
    return "portainer"


class Recovery:
    def __init__(self, engine):
        self.engine = engine
        self.root = Path(engine.backup_root)
        self.workspace = Path(os.getenv("RECOVERY_ROOT") or self.root / "recovery").absolute()

    def ready(self):
        return sorted([p for p in self.workspace.glob("*/result.json")
                       if re.fullmatch("[a-f0-9]{32}", p.parent.name)], key=lambda p: p.stat().st_mtime,
                      reverse=True)

    def remote(self):
        target = self.engine._get_rclone_target_path()
        return target if target.endswith((":", "/")) else target + "/"

    def call(self, args):
        result = self.engine._run_rclone(args, timeout=int(os.getenv("RCLONE_TIMEOUT_SECONDS", "10800")))
        if not result or result.returncode:
            raise RuntimeError("Remote access failed")
        return result.stdout

    def catalog(self, cloud):
        if cloud:
            items = json.loads(self.call(["lsjson", self.remote(), "--files-only", "--include", "*.7z"]))
            self.sizes = {entry["Name"]: entry.get("Size", -1) for entry in items}
            names = list(self.sizes)
        else:
            names = [p.name for p in self.root.glob("*.7z") if p.is_file() and not p.is_symlink()]
        return sorted([n for n in names if re.fullmatch(r"[\w][\w. -]*\.7z", n)], reverse=True)

    def prepare(self, name, cloud, password, *, partial_legacy=False):
        with Job(self.root) as job:
            if job.path.exists() or name not in self.catalog(cloud):
                raise ValueError("Unavailable source")
            self.workspace.mkdir(parents=True, mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.workspace) as work:
                folder = Path(work)
                output = folder / "out"
                output.mkdir(mode=0o700)
                file = folder / "source.7z"
                if cloud:
                    space(folder, self.sizes[name])
                    self.call(["copyto", self.remote() + name, str(file)])
                else:
                    space(folder, (self.root / name).stat().st_size)
                    shutil.copyfile(self.root / name, file)
                index = self.root / "archive_index.json"
                item = json.loads(index.read_text()).get(name) if index.exists() else None
                if item and (not cloud or item["target"] == self.engine._get_rclone_target_path()):
                    if file.stat().st_size != item["size"] or digest(file) != item["hashes"]["sha256"]:
                        raise ValueError("Archive mismatch")
                layout = unpack(file, output, password, partial_legacy=partial_legacy)
                return self.finish(output, name, layout)

    def finish(self, output, name, layout):
        dest = self.workspace / uuid4().hex
        save_json(output / "result.json", dict(name=name, layout=layout,
                  created=datetime.now(timezone.utc).isoformat()))
        output.rename(dest)
        return dest

    def export(self, result, selection):
        with Job(self.root) as job:
            if job.path.exists() or result / "result.json" not in self.ready():
                raise ValueError("Unavailable result")
            path = relative(selection, posix=True)
            if path.parts[0] != "hostfs":
                raise ValueError("Select a restored path")
            src = result / path
            if src.is_symlink() or src.resolve() != src or not src.exists():
                raise ValueError("Invalid selection")
            if (result / "restore_map.json").exists():
                verify(result)
            target = self.workspace / ("export-" + uuid4().hex)
            with tempfile.TemporaryDirectory(dir=self.workspace) as work:
                staged = Path(work) / "out"
                staged.mkdir(mode=0o700)
                copy = staged / src.name
                subprocess.run(["cp", "-aT", "--", str(src), str(copy)], check=True)
                if src.is_dir():
                    if copy.is_symlink() or not copy.is_dir() or any(
                            a != b for a, b in zip_longest(records(src), records(copy))):
                        raise ValueError("Export directory mismatch")
                elif copy.is_symlink() or not copy.is_file() or digest(src) != digest(copy):
                    raise ValueError("Export file mismatch")
                staged.rename(target)
            return target
