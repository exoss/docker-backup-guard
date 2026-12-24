#!/usr/bin/env bash
# Requires an isolated Docker daemon with no other selected containers.
set -euo pipefail
test -z "$(docker ps -aq --filter label=backup.enable=true)"
work=$(mktemp -d)
second=$(mktemp -d "$HOME/guard-trial.XXXXXXXX")
project=guardmount$$
compose() { docker compose -p "$project" -f "$work/docker-compose.yml" "$@"; }
sync_sources() { python3 tools/guard_sources.py -p "$project" -f "$work/docker-compose.yml" --apply; }
cleanup() {
    docker rm -f "$project-test" >/dev/null 2>&1 || true
    compose down -t 1
    if (( EUID == 0 )); then docker volume rm "$project-vol" || true; fi
    rm -rf "$work" "$second"
}
trap cleanup EXIT
test_volume=()
if (( EUID == 0 )); then test_volume=(-v "$project-vol:/other"); fi
mkdir -p "$work/backups" "$work/data/one"
echo other > "$second/other disk"
echo private > "$second/unselected"
echo ok > "$work/data/one/marker"
cat > "$work/docker-compose.yml" <<EOF
services:
  docker-backup-guard:
    image: dbg:trial-211
    command: ["sleep", "180"]
    healthcheck: {disable: true}
    stop_grace_period: 1s
    volumes:
      - ./backups:/backups
EOF
compose up -d
before=$(compose ps -q)
docker run -d --name "$project-test" --label backup.enable=true -v "$work/data/one:/data" -v "$second/other disk:/config:ro" "${test_volume[@]}" dbg:trial-211 sleep 180
touch "$work/backups/restore_active.json"
if sync_sources; then exit 1; fi
test "$before" = "$(compose ps -q)"
rm "$work/backups/restore_active.json"
sync_sources
after=$(compose ps -q)
test "$before" != "$after"
test "$(docker inspect -f '{{range .Mounts}}{{if ne .Destination "/backups"}}{{.RW}} {{end}}{{end}}' "$after" | grep -c true || true)" = 0
test "$(docker exec "$after" cat "/hostfs$work/data/one/marker")" = ok
test "$(docker exec "$after" cat "/hostfs$second/other disk")" = other
docker exec "$after" test ! -e "/hostfs$second/unselected"
sync_sources
test "$after" = "$(compose ps -q)"
echo replacement > "$second/new"
mv "$second/new" "$second/other disk"
sync_sources
after=$(compose ps -q)
test "$(docker exec "$after" cat "/hostfs$second/other disk")" = replacement
docker rm -f "$project-test"
# A deployment requiring the old mount must fail health checks and roll back.
cp "$work/docker-compose.yml" "$work/saved.yml"
sed -i "s|healthcheck: {disable: true}|healthcheck: {test: ['CMD', 'test', '-f', '/hostfs$work/data/one/marker'], interval: 1s, start_period: 1s, retries: 1}|" "$work/docker-compose.yml"
if sync_sources; then exit 1; fi
test ! -e "$work/.guard-sources.pending"
after=$(compose ps -q)
test "$(docker inspect -f '{{.State.Health.Status}}' "$after")" = healthy
test "$(docker exec "$after" cat "/hostfs$work/data/one/marker")" = ok
mv "$work/saved.yml" "$work/docker-compose.yml"
# Simulate a crash during rollback followed by removal of an old bind source.
compose stop -t 1
python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))' < "$work/docker-compose.override.yml" > "$work/.guard-sources.pending"
rm "$second/other disk"
# Exercise the real Guard health check while the source lock is held.
sed -i '/^    command:/d; /^    healthcheck:/d' "$work/docker-compose.yml"
sync_sources
test ! -e "$work/.guard-sources.pending"
test "$(docker inspect -f '{{.State.Health.Status}}' "$(compose ps -q)")" = healthy
test "$after" != "$(compose ps -q)"
docker exec "$(compose ps -q)" test ! -e "/hostfs$second/other disk"
sync_sources
