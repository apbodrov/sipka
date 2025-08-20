#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)

# Build collector
if ! command -v cargo >/dev/null; then echo "Install Rust toolchain"; exit 1; fi
( cd "$ROOT/collector" && cargo build --release )

# Python venv
PYVENV="$ROOT/.venv"
python3 -m venv "$PYVENV"
source "$PYVENV/bin/activate"
pip install -U pip
pip install -r "$ROOT/whispd/requirements.txt" -r "$ROOT/intentd/requirements.txt" -r "$ROOT/actionsd/requirements.txt"

echo "Starting services..."
# Start services
# If Rust toolchain missing, run collector via cargo if available later; otherwise print hint
if [ -x "$ROOT/target/release/sipka-collector" ]; then
  "$ROOT/target/release/sipka-collector" --bind 0.0.0.0:9000 --metrics 0.0.0.0:9092 --forward 127.0.0.1:9124 &
else
  echo "sipka-collector binary not built. Install Rust and run: (cd collector && cargo build --release)" >&2
fi
COLLECTOR_PID=$!
python "$ROOT/whispd/main.py" &
WHISPD_PID=$!
python "$ROOT/intentd/main.py" &
INTENTD_PID=$!
python "$ROOT/actionsd/main.py" &
ACTIONSD_PID=$!

echo "PIDs: collector=$COLLECTOR_PID whispd=$WHISPD_PID intentd=$INTENTD_PID actionsd=$ACTIONSD_PID"

wait -n $COLLECTOR_PID $WHISPD_PID $INTENTD_PID $ACTIONSD_PID
