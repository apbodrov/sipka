#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PROJ="$ROOT/device/esp32-lyrat-adf"

# Check IDF/ADF
: "${IDF_PATH:?Set IDF_PATH (ESP-IDF) and source $IDF_PATH/export.sh}"
: "${ADF_PATH:?Set ADF_PATH (ESP-ADF) path}"

# Source IDF environment if not already
if [ -z "${IDF_PY:-}" ]; then
  # shellcheck source=/dev/null
  . "$IDF_PATH/export.sh"
fi

# Detect serial port unless provided
PORT=${PORT:-}
if [ -z "$PORT" ]; then
  if ls /dev/serial/by-id/* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/serial/by-id/* | head -n1)
  elif ls /dev/ttyUSB* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/ttyUSB* | head -n1)
  elif ls /dev/ttyACM* >/dev/null 2>&1; then
    PORT=$(ls -1 /dev/ttyACM* | head -n1)
  else
    echo "No serial port found. Set PORT=/dev/ttyUSB0 and retry." >&2
    exit 1
  fi
fi

echo "Using PORT=$PORT"

cd "$PROJ"

# Ensure sdkconfig.defaults is used and target set
idf.py -D SDKCONFIG_DEFAULTS=sdkconfig.defaults set-target esp32 build -p "$PORT" flash monitor
