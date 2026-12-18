#!/usr/bin/env bash
# Launch the supervisor fully detached from the terminal / Claude session.
set -eu
cd "$(dirname "$0")/.."
mkdir -p state
rm -f state/STOP
if [ -f state/HALT ]; then
  echo "state/HALT present (cost incident). Review state/incidents.jsonl, then delete state/HALT manually." >&2
  exit 3
fi
setsid nohup scripts/supervise.sh > state/supervisor.stdout 2>&1 < /dev/null &
disown || true
sleep 1
echo "supervisor pid $(cat state/supervisor.pid 2>/dev/null || echo '?')"
