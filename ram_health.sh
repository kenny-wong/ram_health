#!/usr/bin/env bash
# RAM Health on macOS: start, stop or open the dashboard, or install it as a login item.
# Usage: ./ram_health.sh [start|stop|restart|status|version|open|run|log|install|uninstall]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# launchd starts it without the shell profile, so settings (KEY=value lines, such as RAMHEALTH_PORT) live here.
ENV_FILE="$HOME/.config/ram-health/env"
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

STATE="${RAMHEALTH_STATE:-$HOME/.local/state/ram-health}"
PORT="${RAMHEALTH_PORT:-7789}"
PIDFILE="$STATE/server.pid"
LOG="$STATE/server.log"
URL="http://localhost:$PORT"
LABEL="local.ram-health"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
mkdir -p "$STATE"

# The pid of the server that listens on the port, found by the port so a stale pid file cannot mislead.
listener() {
  local pid
  for pid in $(lsof -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null); do
    ps -o args= -p "$pid" | grep -q "ramhealth.server" && { echo "$pid"; return; }
  done
}
running() { [ -n "$(listener)" ]; }
installed() { [ -f "$AGENT" ]; }
loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

wait_up() {
  for _ in $(seq 1 40); do
    curl -s -o /dev/null "$URL/api/version" && { echo "Started: $URL  (log: $LOG)"; return; }
    if [ -f "$PIDFILE" ] && ! kill -0 "$(cat "$PIDFILE")" 2>/dev/null && ! installed; then
      echo "It stopped at start-up:"; tail -20 "$LOG"; exit 1
    fi
    sleep 0.3
  done
  echo "Started, but $URL does not answer yet. Log: $LOG"
}

start() {
  if running; then echo "Already running (pid $(listener)): $URL"; return; fi
  if lsof -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $PORT is used by another program. Set RAMHEALTH_PORT to another port."; exit 1
  fi
  if installed; then
    # the login item: launchd runs it and starts it again if it crashes
    loaded || launchctl bootstrap "$DOMAIN" "$AGENT"
    launchctl kickstart "$DOMAIN/$LABEL"
    wait_up
    return
  fi
  cd "$HERE"
  nohup python3 -m ramhealth.server >>"$LOG" 2>&1 &
  echo $! >"$PIDFILE"
  wait_up
}

stop() {
  local pid
  if loaded; then
    # unload it, or launchd would start it again; it loads again at the next login or `start`
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  fi
  pid="$(listener)"
  rm -f "$PIDFILE"
  if [ -z "$pid" ]; then echo "Stopped."; return; fi
  kill "$pid"
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || { echo "Stopped."; return; }; sleep 0.2; done
  echo "pid $pid did not stop; kill it with: kill -9 $pid"; exit 1
}

install_agent() {
  mkdir -p "$(dirname "$AGENT")"
  cat >"$AGENT" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string><string>$HERE/ram_health.sh</string><string>run</string>
  </array>
  <key>RunAtLoad</key><true/>
  <!-- start it again when it crashes, not when it is stopped on purpose -->
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
EOF
  plutil -lint "$AGENT" >/dev/null
  echo "Installed the login item: $AGENT"
  running && stop >/dev/null
  start
}

uninstall_agent() {
  loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$AGENT"
  echo "Removed the login item. RAM Health is stopped; ./ram_health.sh start runs it without launchd."
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status)
    if running; then
      echo "Running (pid $(listener)): $URL$(loaded && echo ', started by launchd at login')"
      curl -s "$URL/api/version" | python3 -c '
import json, sys
v = json.load(sys.stdin)
print("Version %(version)s, build %(build)s" % v)
if v["stale"]: print("The server code on disk changed: ./ram_health.sh restart to load it.")
' 2>/dev/null || true
    else echo "Not running.$(installed && echo ' The login item is installed: ./ram_health.sh start')"; exit 1; fi ;;
  open) running || start; open "$URL" ;;
  run) cd "$HERE" && exec python3 -m ramhealth.server ;;
  log) tail -f "$LOG" ;;
  version) cd "$HERE" && python3 -B -c 'from ramhealth import version as v; i = v.build_info(); print("%s (build %s, code on disk)" % (i["version"], i["build"]))' ;;
  install) install_agent ;;
  uninstall) uninstall_agent ;;
  *) sed -n 2,3p "$0"; exit 2 ;;
esac
