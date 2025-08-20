#!/usr/bin/env bash
set -euo pipefail
ROOT=/root/sipka
RUNTIME="$ROOT/runtime"
mkdir -p "$RUNTIME"

# Use venv python explicitly
PY="$ROOT/.venv/bin/python"

# Start child and record pid
start_child() {
  local cmd="$1" pidfile="$2" logfile="$3"
  stdbuf -oL -eL bash -lc "$cmd" >>"$logfile" 2>&1 &
  echo $! > "$pidfile"
}

# Stop children
stop_children() {
  for p in /run/sipka-collector.pid /run/whispd.pid /run/intentd.pid /run/actionsd.pid; do
    [ -f "$p" ] && kill -TERM "$(cat "$p" 2>/dev/null)" 2>/dev/null || true
  done
}

# Reload (hot reload intent rules)
reload_children() {
  # Prefer HTTP reload, fallback to SIGHUP
  curl -sS -X POST http://127.0.0.1:9130/reload >/dev/null 2>&1 || {
    [ -f /run/intentd.pid ] && kill -HUP "$(cat /run/intentd.pid)" 2>/dev/null || true
  }
}

term() { stop_children; exit 0; }
hup()  { reload_children; }
trap term TERM INT
trap hup HUP

# Kill leftovers from previous runs
pkill -f 'sipka-collector' 2>/dev/null || true
pkill -f '/root/sipka/(whispd|intentd|actionsd)/main.py' 2>/dev/null || true

# Start services
start_child "$ROOT/target/release/sipka-collector --bind 0.0.0.0:9000 --metrics 0.0.0.0:9092 --forward 127.0.0.1:9124" /run/sipka-collector.pid "$RUNTIME/collector.log"
# Use large-v3 now that model is prefetched
export WHISPD_MODEL="large-v3"
export WHISPD_MAX_CONCURRENCY="1"
start_child "$PY $ROOT/whispd/main.py" /run/whispd.pid "$RUNTIME/whispd.log"
start_child "$PY $ROOT/intentd/main.py" /run/intentd.pid "$RUNTIME/intentd.log"
# keep actionsd in foreground? We still background but monitor with wait -n
start_child "$PY $ROOT/actionsd/main.py" /run/actionsd.pid "$RUNTIME/actionsd.log"

# Monitor: if any child exits, stop others and exit non-zero (systemd will restart)
while true; do
  if ! kill -0 "$(cat /run/actionsd.pid 2>/dev/null || echo 0)" 2>/dev/null; then break; fi
  if ! kill -0 "$(cat /run/intentd.pid 2>/dev/null || echo 0)" 2>/dev/null; then break; fi
  if ! kill -0 "$(cat /run/whispd.pid 2>/dev/null || echo 0)" 2>/dev/null; then break; fi
  if ! kill -0 "$(cat /run/sipka-collector.pid 2>/dev/null || echo 0)" 2>/dev/null; then break; fi
  sleep 1
done
stop_children
exit 1
