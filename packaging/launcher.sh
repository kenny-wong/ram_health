#!/bin/bash
# RAM Health.app: start the server from the app's own copy of the code unless one already listens on the port,
# then open the dashboard. The server keeps running after this script ends; stop it with `ram_health.sh stop`
# or by its port.
#
# An app opened from Finder gets a bare PATH and none of the shell profile, so this adds Homebrew (python3) and
# reads optional settings, such as RAMHEALTH_PORT, from ~/.config/ram-health/env (KEY=value lines).
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
ENV_FILE="$HOME/.config/ram-health/env"
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi

STATE="${RAMHEALTH_STATE:-$HOME/.local/state/ram-health}"
PORT="${RAMHEALTH_PORT:-7789}"
export RAMHEALTH_PORT="$PORT"
URL="http://localhost:$PORT"
mkdir -p "$STATE"

if ! lsof -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  PY="$(command -v python3 || echo /usr/bin/python3)"
  cd "$RES" || exit 1
  # -B: no __pycache__ inside the app, which would break its signature (Gatekeeper then calls it damaged)
  nohup "$PY" -B -m ramhealth.server >>"$STATE/server.log" 2>&1 </dev/null &
  echo $! >"$STATE/server.pid"
  disown
  for _ in $(seq 1 40); do
    curl -s -o /dev/null "$URL" && break
    sleep 0.25
  done
fi
open "$URL"
