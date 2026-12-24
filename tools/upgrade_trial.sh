#!/usr/bin/env bash
# Run from the repository root with locally built images. Uses disposable data only.
set -euo pipefail
new=${GUARD_TEST_IMAGE:-dbg:trial-210}
export GUARD_IMAGE="$new"
old=${GUARD_PREVIOUS_IMAGE:-ghcr.io/exoss/docker-backup-guard:1.3.0}
docker image inspect "$new" "$old" >/dev/null
work=$(mktemp -d)
project=guardtrial${work##*.}
project=${project,,}
fixture="$project-test"
export COMPOSE_PROJECT_NAME="$project"
compose() { docker compose --env-file /dev/null -f docker-compose.yml "$@"; }
previous() { docker compose --env-file /dev/null -f old.yml "$@"; }
pinned() { docker compose --env-file /dev/null -f old.yml -f compose.v130-pinned.yml "$@"; }
migration() { docker compose --env-file /dev/null -p "$project-migration" -f compose.migrate.yml run --rm --no-deps -T migrate "$@"; }
cleanup() {
    previous down -t 1 >/dev/null 2>&1 || true
    if [[ -f compose.v130-pinned.yml ]]; then
        awk '/image: guard-rollback/ {print $2}' compose.v130-pinned.yml | while read -r pin; do
            docker image rm "$pin" >/dev/null 2>&1 || true
        done
    fi
    compose down >/dev/null 2>&1 || true
    docker rm -f "$fixture" "$project-ui" >/dev/null 2>&1 || true
    docker run --rm --network none -v "$work:/trial" "$new" python -c \
        'from pathlib import Path; import shutil
for p in Path("/trial").iterdir():
    if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
    else: p.unlink()'
    rmdir "$work"
}
cp -r deploy docker-compose.yml compose.migrate.yml tools/preserve_legacy.sh "$work"
if [[ -n ${GUARD_OLD_COMPOSE:-} ]]; then
    cp "$GUARD_OLD_COMPOSE" "$work/old.yml"
else
    git show v1.3.0:docker-compose.yml > "$work/old.yml"
fi
cd "$work"
trap cleanup EXIT
# Keep the original service names and build declaration. Isolate ports and mounts.
proxy=$(compose config --images | grep '^haproxy:')
sed -i -e '/container_name:/d' -e '/ports:/,+1d' -e '/:ro$/d' \
    -e "s|image: tecnativa/docker-socket-proxy|image: $proxy|" \
    -e '/^    volumes:$/d' -e '/^      - \.\//d' \
    -e '/^    restart:/c\    entrypoint: ["sleep", "600"]' old.yml
printf 'services:\n  docker-backup-guard:\n    image: %s\n' "$old" > old-image.yml
docker compose -f old.yml -f old-image.yml up -d --no-build --pull never
COMPOSE_FILE=old.yml bash preserve_legacy.sh
previous down -t 1
mkdir -p data config/rclone backups keys config/guard cloud
touch .env
printf '[fixture]\ntype = local\n' > config/rclone/rclone.conf
echo 'v1.3.0 document' > data/document
echo literal > 'data/a\b.txt'
ln -s document data/alias
ln -s /etc/localtime data/external
mkfifo data/pipe
docker run --rm --network none -v "$work/backups:/backups" -v "$work/.env:/app/.env" -i "$old" python - <<'PY'
import secrets
from app.security import encrypt_value
from pathlib import Path
entries = dict(BACKUP_PASSWORD=encrypt_value(secrets.token_urlsafe(24)),
               WEB_UI_USERNAME=encrypt_value("Özgür"), WEB_UI_PASSWORD=encrypt_value("geçici parola 2026"),
               RCLONE_REMOTE_NAME="fixture", RCLONE_DESTINATION="cloud", RCLONE_CONFIG_PATH="/app/rclone.conf",
               SCHEDULE_ENABLE="true", SCHEDULE_TIME="03:10", RETENTION_DAYS=0)
Path(".env").write_text("".join(f"{k}={v}\n" for k,v in entries.items()))
PY
compose up -d socket-proxy
docker run -d --stop-timeout 1 --no-healthcheck --name "$fixture" --label backup.enable=true --network none -v "$work/data:/data:ro" "$new" sh -c 'trap "exit 0" TERM; while :; do sleep 1; done' >/dev/null
legacy=(-v "$work/.env:/app/.env:ro" -v "$work/config/rclone/rclone.conf:/app/rclone.conf:ro")
current=(-v "$work/config/guard:/app/.env" -v "$work/keys:/run/guard-keys")
trial() {
    local phase=$1 image=$2
    shift 2
    docker run --rm -i --network "${project}_control" -e DOCKER_HOST=tcp://socket-proxy:2375 \
        -e "TEST_ID=$fixture" -e "SOURCE=$work/data" -e "PHASE=$phase" \
        -v "$work/backups:/backups" -v "$work/cloud:/app/cloud" -v "$work/data:/hostfs$work/data:ro" \
        "$@" "$image" python -B - <<'PY'
import os
from pathlib import Path
from app.engine import BackupEngine
from app.security import decrypt_value
phase = os.environ["PHASE"]
if phase in ("compat", "migrated"):
    from app.preflight import check
    from app.layout import CURRENT
    from app.access import matches, current_credentials
    check(CURRENT)
    assert CURRENT.legacy == (phase == "compat")
engine = BackupEngine()
assert os.getenv("SCHEDULE_ENABLE") == "true" and os.getenv("SCHEDULE_TIME") == "03:10"
assert engine._get_rclone_target_path() == "fixture:cloud"
if phase in ("compat", "migrated"):
    from app.recovery import Recovery
    assert matches("Özgür", "geçici parola 2026", *current_credentials())
    reader = Recovery(engine)
    archive = Path("/app/original-name").read_text().strip()
    assert archive in reader.catalog(True)
    password = decrypt_value(os.environ["BACKUP_PASSWORD"])
    try:
        reader.prepare(archive, True, password)
    except ValueError as exc:
        assert str(exc) in ("External link", "Unsupported FIFO")
    else:
        raise AssertionError("Strict recovery accepted external link or FIFO")
    result = reader.prepare(archive, True, password, partial_legacy=True)
    import json
    omitted = json.loads((result / "omissions.json").read_text())
    assert sorted(Path(entry).name for entry in omitted) == ["external", "pipe"]
    folder = result / "hostfs" / os.environ["SOURCE"][1:]
    assert (folder / "document").read_text().strip() == "v1.3.0 document"
    assert (folder / "alias").is_symlink()
    assert (folder / r"a\b.txt").read_text().strip() == "literal"
unit = engine.client.containers.get(os.environ["TEST_ID"])
before = unit.attrs["State"]["StartedAt"]
if phase == "migrated":
    # Use the real schedule dispatcher with an overdue job and fixture-only inventory.
    import schedule
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from app import scheduler_service as service
    def tick(delay):
        if delay == 2:
            return
        job, = schedule.get_jobs("backup")
        assert job.at_time.strftime("%H:%M") == "03:10"
        job.next_run = datetime.now() - timedelta(seconds=1)
        schedule.run_pending()
        raise KeyboardInterrupt
    with patch.object(engine, "get_backup_candidates", return_value=[unit]), \
         patch.object(engine, "coverage_warning", return_value=""), \
         patch.object(service, "BackupEngine", return_value=engine), \
         patch.object(engine, "perform_backup", wraps=engine.perform_backup) as backup:
        # Only the scheduler loop uses this replacement, never the worker.
        from types import SimpleNamespace
        try:
            with patch.object(service, "time", SimpleNamespace(sleep=tick)):
                service.scheduler_loop()
        except KeyboardInterrupt:
            pass
        service._worker.join(180)
        assert not service._worker.is_alive()
        backup.assert_called_once_with()
        assert json.loads(Path("/backups/backup_state.json").read_text())["last_status"] == "success"
else:
    assert engine.perform_backup(container_id=unit.id)
unit.reload()
assert unit.status == "running" and unit.attrs["State"]["StartedAt"] != before
print(phase, "OK")
PY
}
trial old "$old" "${legacy[@]}"
rm data/external data/pipe
startup() {
    docker run --rm -d --name "$project-ui" --network none -v "$work/backups:/backups" "$@" "$new" >/dev/null
    for attempt in {1..30}; do
        if docker exec "$project-ui" sh -c 'python -m app.healthcheck && curl -fsS http://localhost:8501/_stcore/health && grep -q "Scheduled for 03:10" logs/app.log'; then
            docker stop "$project-ui" >/dev/null
            return
        fi
        sleep 1
    done
    return 1
}
docker run --network none --rm -v "$work:/trial" "$new" sh -c 'basename /trial/cloud/*.7z > /trial/original-name'
legacy+=(-v "$work/original-name:/app/original-name:ro")
current+=(-v "$work/original-name:/app/original-name:ro")
startup "${legacy[@]}"
trial compat "$new" "${legacy[@]}"
migration check
migration apply
migration apply
startup "${current[@]}"
trial migrated "$new" "${current[@]}"
# Only the disposable fixture is mapped for live replacement.
echo "newer content" > data/document
docker run --rm -i --network "${project}_control" -e DOCKER_HOST=tcp://socket-proxy:2375 \
    -e "TEST_ID=$fixture" -e "SOURCE=$work/data" -v "$work:/targets$work" \
    -v "$work/backups:/backups" -v "$work/cloud:/app/cloud" "${current[@]}" "$new" python -B - <<'LIVE'
import os
from pathlib import Path
from app.engine import BackupEngine
from app.live import LiveRestore
from app.recovery import Recovery
from app.security import decrypt_value
engine = BackupEngine()
reader = Recovery(engine)
source = os.environ["SOURCE"]
archive, = [name for name in reader.catalog(True) if name.startswith("Backup_")]
folder = reader.prepare(archive, True, decrypt_value(os.environ["BACKUP_PASSWORD"]))
live = LiveRestore("/backups", engine.client, {"mounts": {source: source}})
plan = live.preview(folder)
fixture = engine.client.containers.get(os.environ["TEST_ID"])
if plan["restart"] != [(fixture.name, fixture.id)]:
    raise RuntimeError("Unexpected trial container selection")
status = live.apply(folder, plan["confirm"])
assert status["status"] == "applied"
assert (Path("/targets" + source) / "document").read_text().strip() == "v1.3.0 document"
fixture.reload()
assert fixture.status == "running"
print("Live restore of 2.1.0 fixture OK")
LIVE
docker run --network none --rm "${current[@]}" "$new" sh -c 'echo "# refreshed" >> /app/.env/rclone.conf'
migration rollback
compose down
pinned up -d --no-build --pull never
for service in docker-backup-guard socket-proxy; do
    expected=$old
    if [[ $service == socket-proxy ]]; then expected=$proxy; fi
    test "$(docker inspect --format '{{.Image}}' "$(pinned ps -q "$service")")" = "$(docker image inspect --format '{{.Id}}' "$expected")"
done
pinned down -t 1
compose up -d socket-proxy
trial rollback "$old" "${legacy[@]}"
migration check
migration apply
docker run --network none --rm "${current[@]}" "$new" grep -q refreshed /app/.env/rclone.conf
startup "${current[@]}"
test "$(find cloud -name '*.7z' | wc -l)" -eq 4
echo "Upgrade and rollback verified on $(uname -m)"
