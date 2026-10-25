#!/usr/bin/env bash
# Start the Capture local server.
#
# Usage:
#   ./run-server.sh            # start server on 127.0.0.1:8765 (foreground)
#   CAPTURE_PORT=9000 ./run-server.sh
#
# Optional env vars:
#   CAPTURE_PORT   port override (default 8765)
#   CAPTURE_DATA   data file override (default server/data/artefacts.jsonl)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="$SCRIPT_DIR/server"
VENV="$SERVER_DIR/.venv"

# Create + install deps on first run (idempotent after).
if [ ! -x "$VENV/bin/python" ]; then
  echo ">> Creating virtualenv at $VENV"
  python3 -m venv "$VENV"
fi

if ! "$VENV/bin/python" -c "import fastapi, uvicorn" 2>/dev/null; then
  echo ">> Installing server dependencies..."
  "$VENV/bin/pip" install -q -r "$SERVER_DIR/requirements.txt"
fi

PORT="${CAPTURE_PORT:-8765}"

echo ">> Starting Capture server on http://127.0.0.1:$PORT"
echo ">> Data file: ${CAPTURE_DATA:-$SERVER_DIR/data/artefacts.jsonl}  (press Ctrl+C to stop)"
cd "$SERVER_DIR"
exec "$VENV/bin/python" -m uvicorn server:app --host 127.0.0.1 --port "$PORT"
