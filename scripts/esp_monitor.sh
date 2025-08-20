#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PROJ="$ROOT/device/esp32-lyrat-adf"
LOG_DIR="$ROOT/runtime"
LOG_FILE="$LOG_DIR/esp32-monitor.log"
PID_FILE="$LOG_DIR/esp32-monitor.pid"
CMD=${1:-start}

# Ensure IDF
: "${IDF_PATH:?Set IDF_PATH and source $IDF_PATH/export.sh}"
. "$IDF_PATH/export.sh"

# Resolve port
PORT=${PORT:-}
if [ -z "$PORT" ]; then
  if ls /dev/serial/by-id/* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/serial/by-id/* | head -n1)
  elif ls /dev/ttyUSB* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/ttyUSB* | head -n1)
  elif ls /dev/ttyACM* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/ttyACM* | head -n1)
  else
    echo "No serial port found. Set PORT=/dev/ttyUSB0" >&2; exit 1
  fi
fi

mkdir -p "$LOG_DIR"

start() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Monitor already running (pid $(cat "$PID_FILE"))."
    exit 0
  fi
  echo "Starting ESP32 monitor on $PORT; logging to $LOG_FILE"
  (
    cd "$PROJ"
    # Configure serial and read raw
    stty -F "$PORT" 115200 cs8 -cstopb -parenb -ixon -ixoff -crtscts -echo raw
    stdbuf -oL -eL cat "$PORT" 2>&1 |
      awk '{ cmd="date +%F"; cmd | getline d; close(cmd); cmd2="date +%T"; cmd2 | getline t; close(cmd2); print d, t, $0; fflush(); }' >> "$LOG_FILE"
  ) &
  echo $! > "$PID_FILE"
  disown || true
}

stop() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    kill "$(cat "$PID_FILE")" || true
    rm -f "$PID_FILE"
    echo "Monitor stopped."
  else
    echo "Monitor not running."
  fi
}

status() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "running (pid $(cat "$PID_FILE"))"
  else
    echo "stopped"
  fi
}

tail_log() {
  echo "Tailing $LOG_FILE (Ctrl-C to exit)"
  tail -n 200 -F "$LOG_FILE"
}

case "$CMD" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  tail) tail_log ;;
  *) echo "Usage: $0 {start|stop|status|tail}"; exit 1 ;;
esac
