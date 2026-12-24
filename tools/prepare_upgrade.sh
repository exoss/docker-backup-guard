#!/usr/bin/env bash
# Run after preserving and stopping the old installation, from the new deployment directory.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
project=${COMPOSE_PROJECT_NAME:?Set COMPOSE_PROJECT_NAME to the original project name}
compose=(docker compose --env-file /dev/null -p "$project" -f docker-compose.yml)
if (( EUID != 0 )); then
    echo "Run on the Docker host with sudo to access the migration lock and volume directories." >&2
    exit 1
fi
running=$("${compose[@]}" ps -q docker-backup-guard)
if [[ -n "$running" ]]; then
    echo "Stop Guard before migrating." >&2
    exit 1
fi
migration=(docker compose --env-file /dev/null -p "$project-migration" -f compose.migrate.yml run --rm --no-deps -T migrate)
"${migration[@]}" check </dev/null
"${migration[@]}" apply </dev/null
python3 -I "$here/guard_sources.py" -p "$project" --apply --prepare "$@"
"${compose[@]}" run --rm --no-deps -T docker-backup-guard python - < "$here/check_connections.py"
echo "Prepared. Review dashboard login, timezone, schedule, retention and sources before startup."
