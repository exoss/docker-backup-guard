#!/bin/bash
set -eu
umask 077
python3 -m app.preflight

rm -f /tmp/backup-guard-scheduler.alive
python3 -m app.scheduler_service &
scheduler=$!
streamlit run main.py --server.address=0.0.0.0 &
ui=$!

shutdown() {
    trap - TERM INT
    kill -TERM "$scheduler" "$ui" 2>/dev/null || true
    wait "$scheduler" "$ui" 2>/dev/null || true
}
trap 'shutdown; exit 0' TERM INT
wait -n "$scheduler" "$ui" || true
echo "A service exited unexpectedly. Stopping both processes." >&2
shutdown
exit 1
