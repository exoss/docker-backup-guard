# This module contains the backup and restore logic.
import json
import logging
import docker
import os
import time
from pathlib import Path
from uuid import uuid4
import re
from app.archives import ArchiveStore, save_json
from app.recovery import check_tar, write_map
from app.restic import Restic
from app.snapshot import (Job, Snapshot, approved_omissions, check_space, copy_path,
                          covered, exclude_unsupported, mounted_sources, plan_groups, roots)
import shutil
import subprocess
import requests

import urllib.parse
from datetime import datetime
from dotenv import load_dotenv
from app.layout import CURRENT
from app.api_handlers import APIHandler
from app.config import get_env_bool, require_success
from app.languages import get_text
from app.security import decrypt_value
from app.settings import RCLONE

# Performance Optimization: Use a shared requests.Session() for connection pooling.
# This prevents TCP handshake and TLS negotiation overhead on repeated API calls.
_shared_engine_session = requests.Session()

# Module-level constants for performance optimizations (O(1) lookups and memory efficiency)
EXCLUDED_PATHS = frozenset(
    [
        "/",
        "/proc",
        "/sys",
        "/dev",
        "/run",
        "/tmp",
        "/var/run",
        "/var/lib/docker",
        "/etc/localtime",
        "/etc/timezone",
        "/var/run/docker.sock",
    ]
)
TRANSITION_STATES = frozenset(["restarting", "paused", "dead"])
VALID_MOUNT_TYPES = frozenset(["bind", "volume"])


class BackupEngine:
    def __init__(self):
        try:
            self.client = docker.from_env()
        except Exception as e:
            print(f"Docker connection error: {e}")
            self.client = None

        self.backup_root = "/backups"
        os.makedirs(self.backup_root, exist_ok=True)

        # Load env
        env_path = CURRENT.config
        load_dotenv(dotenv_path=env_path, interpolate=CURRENT.legacy)

        self.rclone_config = RCLONE
        self.rclone_remote_name = os.getenv("RCLONE_REMOTE_NAME", "remote")
        self.rclone_destination = os.getenv("RCLONE_DESTINATION", "backups")

        # Decrypt sensitive fields
        self.backup_password = None
        self.healthcheck_url = decrypt_value(os.getenv("HEALTHCHECK_URL"))
        self.verify_ssl = get_env_bool("VERIFY_SSL", True)
        self.portainer_api_configured = bool(
            os.getenv("PORTAINER_URL") and os.getenv("PORTAINER_TOKEN")
        )

        # Setup Logging
        log_dir = "logs"
        os.makedirs(log_dir, exist_ok=True)

        # Configure root logger if not already configured with a file handler
        root_logger = logging.getLogger()
        if not any(isinstance(h, logging.FileHandler) for h in root_logger.handlers):
            fh = logging.FileHandler(os.path.join(log_dir, "app.log"))
            fh.setFormatter(
                logging.Formatter(
                    "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
                )
            )
            root_logger.addHandler(fh)
            # Ensure level is at least INFO
            root_logger.setLevel(logging.INFO)

        self.logger = logging.getLogger("BackupEngine")

    def _get_rclone_target_path(self):
        destination = (self.rclone_destination or "").strip()
        destination = destination.lstrip("/")
        if destination:
            return f"{self.rclone_remote_name}:{destination}"
        return f"{self.rclone_remote_name}:"

    def _run_rclone(self, args, timeout=600):
        if not os.path.exists(self.rclone_config):
            self._log(
                f"Rclone configuration file not found: {self.rclone_config}", "WARNING"
            )
            return None

        cmd = ["rclone", *args, "--config", self.rclone_config]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout
            )
            self._log_rclone(result.stderr, result.returncode)
            return result
        except subprocess.TimeoutExpired as exc:
            self._log_rclone(exc.stderr, True)
            self._log(f"Rclone {args[0]} timed out after {timeout}s", "ERROR")
        except OSError:
            self._log("Rclone execution failed", "ERROR")
        return None

    def _log_rclone(self, stderr, failed):
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        for line in (stderr or "").splitlines():
            if failed or re.search("retry|attempt|error", line, re.I):
                self._log("rclone: " + re.sub(r"(?i)(?:https?://|[^ ]*(?:token|secret|password|key)=)\S+", "[redacted]", line), "WARNING")

    def _log(self, message, level="INFO"):
        """Simple logging function wrapper around logging module"""
        lvl = getattr(logging, level.upper(), logging.INFO)
        self.logger.log(lvl, message)
        # Also print to stdout if not handled by root logger (redundancy check, though root usually has StreamHandler)
        # print(f"[{level}] {message}")

    def _send_healthcheck(self, status="success"):
        if not self.healthcheck_url:
            return
        url = self.healthcheck_url.strip()
        try:
            if "hc-ping.com" in url:
                url = url.rstrip("/") + {"start": "/start", "failure": "/fail"}.get(status, "")
            elif status == "start":
                return
            elif "/api/push/" in url:
                parsed = urllib.parse.urlparse(url)
                query = urllib.parse.parse_qs(parsed.query)
                query.update(status=["up" if status == "success" else "down"], msg=[status])
                url = parsed._replace(query=urllib.parse.urlencode(query, doseq=True)).geturl()
            elif status == "failure":
                # Unknown success-only endpoint. Never send a false success.
                return
            response = _shared_engine_session.get(url, timeout=10, allow_redirects=False, verify=self.verify_ssl)
            require_success(response)
        except Exception:
            self._log("Healthcheck delivery failed", "WARNING")

    def _run_encrypted_7z(
        self, archive_path, source_path, cwd=None, extra_args=None, timeout=None
    ):
        """Runs 7z while providing the password via stdin instead of argv."""
        cmd = ["7z", "a", "-t7z", "-mx=3", "-mhe=on"]
        if extra_args:
            cmd.extend(extra_args)
        cmd.extend(["-p", archive_path, source_path])

        password_input = f"{self.backup_password}\n{self.backup_password}\n"
        return subprocess.run(
            cmd,
            cwd=cwd,
            input=password_input,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def _state(self, kind, status, size=0, count=0, issues=None):
        path = Path(self.backup_root) / "backup_state.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        entry = data if kind == "full" else data.setdefault("scopes", {}).setdefault(kind, {})
        now = datetime.now().isoformat(timespec="seconds")
        entry.update(last_status=status, last_attempt=now, issues=issues or [])
        if status == "success":
            entry.update(last_success=now, last_size_bytes=size, protected_containers=count)
        save_json(path, data)

    def _resolve_host_path(self, host_path):
        """
        Resolves a host path to the container's mount point.
        If the path starts with /var/lib/docker/volumes, it assumes it's a named volume
        and is already mounted at the same path.
        Otherwise, it prepends /hostfs to access the host filesystem.
        """
        if host_path.startswith("/var/lib/docker/volumes"):
            return host_path

        # Remove leading slash to join correctly
        clean_path = host_path.lstrip("/")
        return os.path.join("/hostfs", clean_path)

    def get_container_volumes(self, container):
        """Finds container volume and bind mount paths (on Host), excluding system paths."""
        mounts = []

        for mount in container.attrs["Mounts"]:
            # Bind mounts and Volumes
            if mount["Type"] in VALID_MOUNT_TYPES:
                source = mount["Source"]

                # --- EXCLUSION LOGIC ---
                # 1. Exact match exclusion
                if source in EXCLUDED_PATHS:
                    self._log(
                        f"Skipping system path: {source} (Container: {container.name})",
                        "WARNING",
                    )
                    continue

                # 2. Subdirectory match for critical system paths (e.g. /proc/cpuinfo, /dev/mem)
                # Performance optimization: str.startswith accepts a tuple of strings natively,
                # which is evaluated in C and is significantly faster than any() with a generator.
                if source.startswith(("/proc/", "/sys/", "/dev/", "/run/")):
                    self._log(
                        f"Skipping system sub-path: {source} (Container: {container.name})",
                        "WARNING",
                    )
                    continue

                # 3. Special case: Root mount (/)
                # Dashdot/Glances often mount / as /hostfs. If source is /, we skip.
                if source == "/":
                    self._log(
                        f"Skipping Root FS mount: {source} (Container: {container.name})",
                        "WARNING",
                    )
                    continue
                # -----------------------

                resolved_path = self._resolve_host_path(source)
                mounts.append(resolved_path)
        return mounts

    def _is_portainer(self, container):
        """Checks if a container is Portainer based on image name."""
        try:
            # Prevent N+1 API calls by accessing image info from pre-loaded attributes
            # instead of using container.image, which triggers a lazy-loading API call.
            image_name = (
                container.attrs.get("Config", {}).get("Image")
                or container.attrs.get("Image")
                or ""
            )
            if "portainer/portainer" in image_name:
                return True
        except Exception:
            pass
        # Fallback: check name
        if "portainer" in container.name.lower():
            return True
        return False

    def unprotected_containers(self):
        """Return names, or None when Docker cannot provide a full inventory."""
        try:
            names = []
            for container in self.client.containers.list(all=True):
                if container.labels.get("backup.enable") in ("true", "false"):
                    continue
                if self.portainer_api_configured and self._is_portainer(container):
                    continue
                if self.get_container_volumes(container):
                    names.append(container.name)
            return sorted(names)
        except Exception:
            self._log("Docker backup inventory unavailable", "WARNING")
            return None

    def coverage_warning(self, lang):
        names = self.unprotected_containers()
        if names is None:
            return get_text(lang, "inventory_unavailable")
        if names:
            return get_text(lang, "unprotected").format(names=", ".join(names))
        return ""

    def get_backup_candidates(self):
        """Finds containers to backup (backup.enable=true)"""
        if not self.client:
            return []

        candidates = []
        # Check if Portainer API is configured
        api_configured = self.portainer_api_configured

        # Performance optimization: use Docker API server-side filtering
        # instead of fetching all containers and filtering client-side.
        for container in self.client.containers.list(
            all=True, filters={"label": "backup.enable=true"}
        ):
            # Check if it is Portainer
            if self._is_portainer(container):
                if api_configured:
                    self._log(
                        f"Detected Portainer container: {container.name}. Skipping file-level backup in favor of API backup.",
                        "INFO",
                    )
                    continue
                else:
                    self._log(
                        f"Detected Portainer container: {container.name}, but API credentials missing. Falling back to Stop/Copy backup.",
                        "WARNING",
                    )

            candidates.append(container)
        return candidates

    def _group_containers(self, candidates):
        """Groups containers by Docker Compose Project."""
        groups = {}
        for container in candidates:
            # Check for com.docker.compose.project label
            # Standalone containers get their own group (container.name)
            key = container.labels.get("com.docker.compose.project") or container.name
            groups.setdefault(key, []).append(container)
        return groups

    def _retry_operation(self, func, retries=3, delay=5, *args, **kwargs):
        """Retries a function call with delay."""
        last_exception = None
        for i in range(retries):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                last_exception = e
                self._log(
                    f"Operation failed (Attempt {i+1}/{retries}): {e}. Retrying in {delay}s...",
                    "WARNING",
                )
                time.sleep(delay)
        raise last_exception

    def _notify(self, kind, status, issues=()):
        msg = f"{kind}: {status} " + ", ".join(issues)
        if kind == "full" and status == "success":
            warning = self.coverage_warning(os.getenv("LANGUAGE", "en"))
            if warning:
                msg += "\n" + warning
        self._log(msg, "INFO" if status == "success" else "ERROR")
        try:
            delivered = APIHandler().send_gotify_notification(
                "Docker Backup Guard", msg, priority=5 if status == "success" else 9
            )
        except Exception:
            delivered = False
        if not delivered:
            self._log("Notification delivery failed", "WARNING")
            if status != "success" and kind != "full":
                self._send_healthcheck("failure")

    def _process_group_backup(self, job, members, paths, tree, timeout, result):
        sources = roots(p for c in members for p in paths[c.id])
        if not sources:
            return result
        active = []
        for container in members:
            container.reload()
            if container.status == "running":
                active.append(container)
            elif container.status not in ("created", "exited"):
                result.errors.append(f"state {container.name}")
        job.remember([c.id for c in active])
        pending = []
        try:
            for container in active:
                pending.append(container)
                try:
                    self._retry_operation(container.stop)
                except Exception:
                    result.stop_failed.append(container.name)
            for source in sources:
                try:
                    copy_path(source, tree, timeout)
                    result.copied.append(source)
                except (OSError, subprocess.SubprocessError) as exc:
                    result.errors.append(f"{source} ({type(exc).__name__})")
        finally:
            failed = []
            for container in pending:
                try:
                    if container.name in result.stop_failed:
                        container.reload()
                        if container.status == "running":
                            continue
                    self._retry_operation(container.start)
                except Exception:
                    failed.append(container.id)
                    result.start_failed.append(container.name)
                    self._notify(container.name, "restart failed")
            job.remember(failed)
        return result

    def _snapshot(self, job, stage, container_id, progress, lang, *, incremental=False):
        if container_id:
            container = self.client.containers.get(container_id)
            candidates = [container] if container.labels.get("backup.enable") == "true" else []
        else:
            candidates = self.get_backup_candidates()
        if not candidates:
            raise RuntimeError("No backup candidates")
        tree = stage / "hostfs"
        tree.mkdir()
        result = Snapshot()
        mounts = mounted_sources()
        approved = approved_omissions()
        paths = {}
        for container in candidates:
            try:
                container.reload()
                if not container_id and container.attrs.get("Mounts") == []:
                    self._log(f"No mounts, skipping {container.name}", "WARNING")
                    continue
                sources = []
                for source in self.get_container_volumes(container):
                    # Check before collapsing descendants. cp -a preserves links
                    # and would omit a mounted target beyond a linked ancestor.
                    if os.path.realpath(source) != os.path.normpath(source):
                        result.errors.append(f"Symlink mount: {source}")
                    elif not covered(source, mounts) or not os.path.exists(source):
                        result.errors.append(f"Mount source unavailable: {source}")
                    else:
                        sources.append(source)
                paths[container.id] = roots(sources)
                if not paths[container.id]:
                    result.errors.append(f"No volumes: {container.name}")
            except Exception:
                paths[container.id] = []
                result.errors.append(f"Inspection failed: {container.name}")
        candidates = [c for c in candidates if c.id in paths]
        if not candidates:
            raise RuntimeError("No accessible sources: all labeled containers have no mounts")
        failed = check_space(self.backup_root, [p for values in paths.values() for p in values])
        if failed:
            result.errors.extend(f"Size scan failed: {root}" for root in failed)
            for key, sources in paths.items():
                paths[key] = [p for p in sources if not any(Path(p).is_relative_to(root) for root in failed)]
        if not any(paths.values()):
            raise RuntimeError("No accessible sources: " + ", ".join(result.issues()))
        groups = {name: [c.id for c in group]
                  for name, group in self._group_containers(candidates).items()}
        by_id = {c.id: c for c in candidates}
        plans = plan_groups(groups, paths)
        timeout = max(1, int(os.getenv("COPY_TIMEOUT_SECONDS", "300")))
        for ids in plans:
            members = [by_id[key] for key in ids if paths[key]]
            if not members:
                continue
            if progress:
                progress(get_text(lang, "progress_stopping").format(
                    group=", ".join(c.name for c in members)))
            self._process_group_backup(job, members, paths, tree, timeout, result)
            if result.start_failed:
                result.errors.extend(f"Skipped {by_id[key].name}" for rest in
                                     plans[plans.index(ids) + 1:] for key in rest)
                break
        if not result.copied:
            raise RuntimeError("No data copied: " + ", ".join(result.issues()))
        problems, omissions = exclude_unsupported(tree, approved, incremental=incremental)
        result.errors.extend(problems)
        for path in omissions:
            self._log(f"Approved omission: {path}", "WARNING")
        write_map(stage, [c for c in candidates if paths[c.id]], result.copied, result.issues(),
                  "single" if container_id else "full", omissions=omissions)
        if incremental:
            return stage, result.issues(), len(candidates)
        subprocess.run(["tar", "--format=posix", "--numeric-owner", "--acls", "--xattrs",
                        "-cf", "hostfs.tar", "hostfs", "restore_map.json", "files.jsonl"], cwd=stage, check=True, timeout=3600)
        check_tar(stage / "hostfs.tar", extracting=False)
        shutil.rmtree(tree)
        return stage / "hostfs.tar", result.issues(), len(candidates)

    def _pack(self, source, kind, partial):
        prefix = {"full": "Backup", "portainer": "Portainer_Backup"}.get(kind, kind)
        if partial:
            prefix = "Partial_" + prefix
        name = f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.7z"
        archive = source.parent / name
        result = self._run_encrypted_7z(str(archive), source.name, cwd=str(source.parent),
                                        extra_args=["-mmt=2"], timeout=3600)
        if result.returncode or not archive.stat().st_size:
            raise RuntimeError("Compression failed")
        subprocess.run(["7z", "t", str(archive)], input=self.backup_password + "\n",
                       text=True, capture_output=True, check=True, timeout=3600)
        source.unlink()
        return archive

    def _portainer(self, stage, store):
        check_space(self.backup_root, [])
        folder = stage / "portainer"
        folder.mkdir()
        path = APIHandler().download_portainer_backup(str(folder))
        if not path:
            raise RuntimeError("Portainer download failed")
        subprocess.run(["tar", "-tf", str(path)], check=True, stdout=subprocess.DEVNULL,
                       timeout=600)
        archive = self._pack(Path(path), "portainer", False)
        size = archive.stat().st_size
        if not store.publish(archive, "portainer", False):
            raise RuntimeError("Portainer upload failed")
        return size

    def _recover(self, job):
        kind = job.recover(self.client)
        for folder in Path(self.backup_root).glob("temp_*"):
            if (re.fullmatch(r"temp_(?:portainer_)?[0-9]{8}_[0-9]{6}", folder.name)
                    and folder.is_dir() and not folder.is_symlink()):
                shutil.rmtree(folder)
                self._notify("recovery", "removed abandoned staging", [folder.name])
        if kind:
            issues = ["Interrupted"]
            issues.extend("Missing container " + cid for cid in job.removed)
            issues.extend("Restart pending " + cid for cid in job.unresolved)
            self._state(kind, "failed", issues=issues)
            self._notify(kind, "interrupted", issues)
            if kind == "full":
                self._send_healthcheck("failure")

    def recover_interrupted(self):
        try:
            with Job(self.backup_root) as job:
                self._recover(job)
        except BlockingIOError:
            return
        except Exception:
            self._notify("recovery", "failed")
            self._send_healthcheck("failure")

    def perform_portainer_backup(self, progress_callback=None, lang="en"):
        return self._run_job("portainer", None, progress_callback, lang)

    def perform_backup(self, container_id=None, progress_callback=None, lang="en"):
        kind = f"Container_{container_id}" if container_id else "full"
        return self._run_job(kind, container_id, progress_callback, lang)

    def _run_job(self, kind, container_id, progress, lang):
        try:
            with Job(self.backup_root) as job:
                self._recover(job)
                try:
                    stage = job.begin(kind)
                    return self._execute(job, stage, kind, container_id, progress, lang)
                except BaseException as exc:
                    reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
                    self._notify(kind, "failed", [reason])
                    if kind == "full":
                        self._send_healthcheck("failure")
                    self._state(kind, "failed", issues=[reason])
                    if not isinstance(exc, Exception):
                        raise
                    return False
                finally:
                    if hasattr(job, "data"):
                        job.finish()
        except BlockingIOError:
            self._notify(kind, "busy")
            if progress:
                progress(get_text(lang, "backup_busy"))
        except Exception:
            self._notify(kind, "recovery or state write failed")
            if kind == "full":
                self._send_healthcheck("failure")
        return False

    def _execute(self, job, stage, kind, container_id, progress, lang):
        self._state(kind, "running")
        self.backup_password = decrypt_value(os.getenv("BACKUP_PASSWORD"))
        if not self.backup_password:
            raise RuntimeError("Missing backup password")
        if kind == "full":
            self._send_healthcheck("start")
        mode = os.getenv("BACKUP_MODE", "full")
        if mode not in ("full", "restic"):
            raise ValueError("Invalid backup mode")
        backend = Restic(self) if mode == "restic" and kind != "portainer" else None
        if backend:
            backend.catalog()
        store = ArchiveStore(self.backup_root, self._get_rclone_target_path(),
                             self._run_rclone, self._log)
        failed = store.retry()
        if failed:
            self._notify("pending", "retry failed", failed)
        issues = ["Restart pending " + cid for cid in job.unresolved]
        count = 0
        completed = []
        if kind == "portainer":
            size = self._portainer(stage, store)
        else:
            if kind == "full" and self.portainer_api_configured:
                try:
                    portainer_size = self._portainer(stage, store)
                except Exception:
                    self._state("portainer", "failed")
                    issues.append("Portainer")
                    self._notify("portainer", "failed")
                else:
                    self._state("portainer", "success", portainer_size)
                    completed.append("portainer")
            source, missing, count = self._snapshot(job, stage, container_id, progress, lang,
                                                    incremental=bool(backend))
            issues.extend(missing)
            if backend:
                if progress:
                    progress(get_text(lang, "restore_snapshot_progress"))
                summary = backend.backup(source, kind, bool(issues))
                size = summary["total_bytes_processed"]
            else:
                if progress:
                    progress(get_text(lang, "progress_compressing"))
                archive = self._pack(source, kind, bool(issues))
                size = archive.stat().st_size
                if not store.publish(archive, kind, bool(issues)):
                    raise RuntimeError("Upload or verification failed")
        status = "partial" if issues else "success"
        self._state(kind, status, size, count, issues)
        self._notify(kind, status, issues)
        if kind == "full":
            self._send_healthcheck("failure" if issues else "success")
        if not issues and not failed:
            for scope in completed + ([] if backend else [kind]):
                try:
                    store.prune(scope)
                except Exception:
                    self._notify(scope, "retention suspended")
        return not issues


if __name__ == "__main__":
    BackupEngine().perform_backup()
