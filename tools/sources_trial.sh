#!/usr/bin/env bash
# Requires an isolated Docker daemon with no other selected containers.
set -euo pipefail
test -z "$(docker ps -aq --filter label=backup.enable=true)"
work=$(mktemp -d)
project=guardmount$$
compose() { docker compose -p "$project" -f "$work/docker-compose.yml" "$@"; }
sync_sources() { python3 tools/guard_sources.py -p "$project" -f "$work/docker-compose.yml" --allow-root "$work/data" --apply; }
cleanup() {
    docker rm -f "$project-test" >/dev/null 2>&1 || true
    compose down -t 1
    if (( EUID == 0 )); then docker volume rm "$project-vol" || true; fi
    rm -rf "$work"
}
trap cleanup EXIT
test_volume=()
if (( EUID == 0 )); then test_volume=(-v "$project-vol:/other"); fi
mkdir -p "$work/backups" "$work/data/one"
echo ok > "$work/data/one/marker"
cat > "$work/docker-compose.yml" <<EOF
services:
  docker-backup-guard:
    image: dbg:trial-210
    command: ["sleep", "180"]
    stop_grace_period: 1s
    volumes:
      - ./backups:/backups
EOF
compose up -d
before=$(compose ps -q)
docker run -d --name "$project-test" --label backup.enable=true -v "$work/data/one:/data" "${test_volume[@]}" dbg:trial-210 sleep 180
touch "$work/backups/restore_active.json"
if sync_sources; then exit 1; fi
test "$before" = "$(compose ps -q)"
rm "$work/backups/restore_active.json"
sync_sources
after=$(compose ps -q)
test "$before" != "$after"
test "$(docker inspect -f '{{range .Mounts}}{{if ne .Destination "/backups"}}{{.RW}} {{end}}{{end}}' "$after" | grep -c true || true)" = 0
test "$(docker exec "$after" cat "/hostfs$work/data/one/marker")" = ok
sync_sources
test "$after" = "$(compose ps -q)"
docker rm -f "$project-test"
sync_sources
test "$after" != "$(compose ps -q)"
sync_sources
