#!/usr/bin/env bash
set -euo pipefail

# One-shot ESP32 build/flash/monitor helper for SIPKA
# Usage:
#   ./scripts/flash.sh                 # build + flash + monitor (auto-detect port)
#   ./scripts/flash.sh --no-monitor    # build + flash (no monitor)
#   ./scripts/flash.sh --port /dev/ttyUSB1 [--no-monitor]
#   ENV overrides: IDF_PATH, PORT_OVERRIDE

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PROJ_DIR="$ROOT_DIR/device/esp32-lyrat-adf"
PORT="${PORT_OVERRIDE:-}"
MONITOR=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-monitor) MONITOR=0; shift;;
    --port) PORT="$2"; shift 2;;
    *) echo "Unknown arg: $1" >&2; exit 2;;
  esac
done

# Locate ESP-IDF
: "${IDF_PATH:=${HOME}/esp/esp-idf}"
if [[ ! -d "$IDF_PATH" ]]; then
  echo "IDF_PATH not found: $IDF_PATH" >&2
  exit 1
fi
# shellcheck disable=SC1090
. "$IDF_PATH/export.sh"

# Detect port if not provided
if [[ -z "${PORT}" ]]; then
  PORT_CANDIDATES=( $(ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null || true) )
  if [[ ${#PORT_CANDIDATES[@]} -eq 0 ]]; then
    echo "No serial port found. Plug ESP32 and specify --port /dev/ttyUSB0" >&2
    exit 1
  fi
  PORT="${PORT_CANDIDATES[0]}"
fi

echo "Using port: $PORT"

cd "$PROJ_DIR"

# Build
idf.py build

# Flash
idf.py -p "$PORT" flash

# Monitor (optional)
if [[ $MONITOR -eq 1 ]]; then
  echo "Starting monitor. Exit with Ctrl+]"
  idf.py -p "$PORT" monitor
fi
