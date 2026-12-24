#!/usr/bin/env bash
# Run from the repository root with locally built images. Uses disposable data only.
set -euo pipefail
new=${GUARD_TEST_IMAGE:-dbg:upgrade-dev}
old=${GUARD_PREVIOUS_IMAGE:-ghcr.io/exoss/docker-backup-guard:1.3.0}
docker image inspect "$new" "$old" >/dev/null
work=$(mktemp -d)
project=guardtrial${work##*.}
project=${project,,}
fixture="$project-test"
compose() { docker compose -p "$project" -f docker-compose.yml "$@"; }
migration() { docker compose -p "$project" -f compose.migrate.yml run --rm --no-deps -T migrate "$@"; }
cleanup() {
    compose down >/dev/null 2>&1 || true
    docker rm -f "$fixture" "$project-ui" >/dev/null 2>&1 || true
    docker run --rm --network none -v "$work:/trial" "$new" python -c \
        'from pathlib import Path; import shutil
for p in Path("/trial").iterdir():
    if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
    else: p.unlink()'
    rmdir "$work"
}
cp -r deploy docker-compose.yml compose.migrate.yml "$work"
cd "$work"
trap cleanup EXIT
sed -i "s|    build: .*|    image: $new|" compose.migrate.yml
mkdir -p data config/rclone backups keys config/guard cloud
touch .env
printf '[fixture]\ntype = local\n' > config/rclone/rclone.conf
echo 'v1.3.0 document' > data/document
ln -s document data/alias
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
docker run -d --name "$fixture" --label backup.enable=true --network none -v "$work/data:/data:ro" "$new" sleep 600 >/dev/null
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
    archive = reader.catalog(True)[-1]
    result = reader.prepare(archive, True, decrypt_value(os.environ["BACKUP_PASSWORD"]))
    folder = result / "hostfs" / os.environ["SOURCE"][1:]
    assert (folder / "document").read_text().strip() == "v1.3.0 document"
    assert (folder / "alias").is_symlink()
unit = engine.client.containers.get(os.environ["TEST_ID"])
before = unit.attrs["State"]["StartedAt"]
assert engine.perform_backup(container_id=unit.id)
unit.reload()
assert unit.status == "running" and unit.attrs["State"]["StartedAt"] != before
print(phase, "OK")
PY
}
trial old "$old" "${legacy[@]}"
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
startup "${legacy[@]}"
trial compat "$new" "${legacy[@]}"
migration check
migration apply
migration apply
startup "${current[@]}"
trial migrated "$new" "${current[@]}"
migration rollback
trial rollback "$old" "${legacy[@]}"
test "$(find cloud -name '*.7z' | wc -l)" -eq 4
echo "Upgrade and rollback verified on $(uname -m)"
