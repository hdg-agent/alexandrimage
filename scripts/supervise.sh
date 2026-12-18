#!/usr/bin/env bash
# Supervisor: keeps the generation daemon and the housekeeping loop alive.
# Never restarts after a cost incident (state/HALT present or exit code 3).
# Start detached with:  scripts/start.sh      Stop with: scripts/stop.sh
set -u
cd "$(dirname "$0")/.."
ROOT=$(pwd)
STATE="$ROOT/state"
mkdir -p "$STATE"
exec 9>"$STATE/supervisor.lock"
flock -w 30 9 || { echo "supervisor already running"; exit 0; }  # wait out lingering children of a stopped supervisor
echo $$ > "$STATE/supervisor.pid"
UV="${UV:-$(command -v uv || echo "$HOME/.local/bin/uv")}"
log() { echo "$(date -u +%FT%TZ) supervisor: $*" >> "$STATE/supervisor.log"; }

housekeeping_loop() {
  while [ ! -f "$STATE/STOP" ]; do
    "$UV" run --frozen assetlib housekeep >> "$STATE/housekeep.log" 2>&1 9>&- || log "housekeep exited $?"
    for _ in $(seq 1 180); do [ -f "$STATE/STOP" ] && break; sleep 10; done   # every 30 min
  done
}
NSHARDS=${NSHARDS:-6}
processor_loop() {  # slices raw sheets into assets, independently of request pacing; one loop per shard
  local i=$1
  while [ ! -f "$STATE/STOP" ]; do
    flock -n "$STATE/process.$i.lock" "$UV" run --frozen assetlib process --shard "$i" --of "$NSHARDS" >> "$STATE/process.log" 2>&1 9>&- || log "process $i exited $?"
    sleep 15
  done
}
housekeeping_loop &
HK=$!
PL=""
for i in $(seq 0 $((NSHARDS - 1))); do processor_loop "$i" & PL="$PL $!"; done
trap 'touch "$STATE/STOP"; kill $HK $PL 2>/dev/null; [ -n "${DPID:-}" ] && kill -TERM $DPID 2>/dev/null; wait; rm -f "$STATE/supervisor.pid"; exit 0' TERM INT

backoff=10
while true; do
  if [ -f "$STATE/HALT" ]; then log "HALT present: not starting daemon"; break; fi
  if [ -f "$STATE/STOP" ]; then log "STOP present: exiting"; break; fi
  log "starting daemon"
  started=$(date +%s)
  "$UV" run --frozen assetlib daemon >> "$STATE/daemon.stdout" 2>&1 9>&- &
  DPID=$!
  wait $DPID
  code=$?
  DPID=
  log "daemon exited code=$code"
  if [ "$code" -eq 3 ] || [ -f "$STATE/HALT" ]; then log "cost guard halt: supervisor stops, no automatic recovery"; break; fi
  [ -f "$STATE/STOP" ] && break
  if [ $(( $(date +%s) - started )) -gt 600 ]; then backoff=10; else backoff=$(( backoff * 2 > 600 ? 600 : backoff * 2 )); fi
  sleep "$backoff"
done
touch "$STATE/STOP"
kill $HK $PL 2>/dev/null
wait
rm -f "$STATE/supervisor.pid"
