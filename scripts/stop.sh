#!/usr/bin/env bash
# Graceful stop: the supervisor sees STOP, the daemon receives SIGTERM and finishes its current request.
set -u
cd "$(dirname "$0")/.."
touch state/STOP
[ -f state/supervisor.pid ] && kill -TERM "$(cat state/supervisor.pid)" 2>/dev/null
[ -f state/daemon.pid ] && kill -TERM "$(cat state/daemon.pid)" 2>/dev/null
echo "stop requested"
