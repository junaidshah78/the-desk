#!/usr/bin/env bash
# Start The Desk on macOS / Linux: dashboard + engine on http://127.0.0.1:8765
set -e
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
  echo "Creating the virtual environment..."
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
[ -f .env ] || { cp .env.example .env; echo "Created .env (optional keys go there)."; }
echo "Open http://127.0.0.1:8765"
exec .venv/bin/python -m dashboard.server
