#!/bin/bash
# Double-click to open the Nutricost Landing Page Importer in your browser. Close this window (or press Ctrl+C) to stop it.
cd "$(dirname "$0")" || exit 1
PORT="${NUTRICOST_IMPORTER_PORT:-8510}"  # the Palm Life importer uses 8501 and 8502
URL="http://localhost:$PORT"

if [ ! -x .venv/bin/streamlit ]; then
  echo "The Nutricost Landing Page Importer is not installed yet."
  echo "Open Terminal in this folder and run:  python3 -m venv .venv && .venv/bin/pip install -e ."
  read -r -p "Press Return to close." _
  exit 1
fi

ready() { curl -fs -o /dev/null "$URL/_stcore/health"; }

LISTENER=$(lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN | head -1)
if [ -n "$LISTENER" ] && [ "$(lsof -a -p "$LISTENER" -d cwd -Fn | sed -n 's/^n//p')" != "$(pwd -P)" ]; then
  echo "Port $PORT is in use by another program, so the importer did not start."
  echo "Open Terminal in this folder and run:  NUTRICOST_IMPORTER_PORT=8511 \"./$(basename "$0")\""
  read -r -p "Press Return to close." _
  exit 1
fi

# Streamlit keeps imported modules in memory, so a server started before an update mixes old and new code.
if [ -n "$LISTENER" ] && [ -n "$(find lp_importer -name '*.py' -newerct "$(LC_ALL=C ps -o lstart= -p "$LISTENER")")" ]; then
  echo "The importer was updated while it was running, so it needs a restart."
  echo "Close its other Terminal window (let any import finish first), then double-click this file again."
  read -r -p "Press Return to close." _
  exit 1
fi

if ready; then  # already running from this folder (an earlier double-click): just open it
  echo "The importer is already running. Opening it in your browser."
  open "$URL"
  exit 0
fi

echo "Starting the Nutricost Landing Page Importer..."
echo "Leave this window open while you work. Close it when you're done."
# Headless skips Streamlit's first-run email prompt; this script opens the browser once the server is ready.
.venv/bin/streamlit run lp_importer/app.py --server.port "$PORT" --server.headless true &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null' EXIT INT TERM HUP

for _ in $(seq 1 120); do  # up to about 60 seconds
  kill -0 "$SERVER" 2>/dev/null || { echo "The importer stopped unexpectedly. See the messages above."; read -r -p "Press Return to close." _; exit 1; }
  if ready; then
    open "$URL"
    break
  fi
  sleep 0.5
done
wait "$SERVER"
