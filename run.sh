#!/bin/bash
# Ai Bot by Ritish Labs - macOS launcher. Creates .venv on first run, installs requirements, starts the MT5 bridge
# (under MetaTrader 5 for Mac's Wine) unless BOT_MODE is preview, then starts the app and keeps the Mac awake.
# Usage: ./run.sh [--autostart]
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
mkdir -p runtime

[ -x .venv/bin/python ] || python3 -m venv .venv
VPY="$ROOT/.venv/bin/python"
stamp=.venv/.requirements.stamp
if [ ! -f "$stamp" ] || [ requirements.txt -nt "$stamp" ]; then
  "$VPY" -m pip install --disable-pip-version-check -q -r requirements.txt
  touch "$stamp"
fi
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example (preview mode). Edit it to connect MetaTrader 5 and DeepSeek."
fi

# A random token so only this bot can use the MT5 bridge.
if ! grep -qE '^MT5_BRIDGE_TOKEN=.+' .env; then
  tok="$("$VPY" -c 'import secrets; print(secrets.token_hex(24))')"
  if grep -q '^MT5_BRIDGE_TOKEN=' .env; then
    sed -i '' "s/^MT5_BRIDGE_TOKEN=.*/MT5_BRIDGE_TOKEN=$tok/" .env
  else
    printf '\nMT5_BRIDGE_TOKEN=%s\n' "$tok" >> .env
  fi
fi
chmod 600 .env

envval() {   # a setting from the environment, else from .env
  local k="$1" v="${!1:-}"
  [ -n "$v" ] || v="$(grep -E "^$k=" .env | tail -1 | cut -d= -f2- | sed 's/^"//;s/"$//' || true)"
  printf '%s' "$v"
}
MODE="$(envval BOT_MODE | tr '[:upper:]' '[:lower:]')"; MODE="${MODE:-preview}"
BRIDGE_PORT="$(envval MT5_BRIDGE_PORT)"; BRIDGE_PORT="${BRIDGE_PORT:-8766}"

bridge_pid="" app_pid=""
cleanup() {
  [ -z "$app_pid" ] || kill "$app_pid" 2>/dev/null || true
  [ -z "$bridge_pid" ] || kill "$bridge_pid" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' INT TERM
port_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

if [ "$MODE" != "preview" ]; then
  source scripts/mac_env.sh
  [ -x "$WINE" ] || { echo "MetaTrader 5 for Mac was not found at '$MT5_APP'."; exit 1; }
  [ -f "$WIN_PY" ] || { echo "The MT5 bridge needs a one-time setup: run scripts/mac_setup.sh"; exit 1; }
  if ! pgrep -f terminal64.exe >/dev/null; then
    echo "Opening MetaTrader 5..."
    open -ga "$MT5_APP"
    sleep 15
  fi
  if port_open "$BRIDGE_PORT"; then
    echo "MT5 bridge already running on 127.0.0.1:$BRIDGE_PORT."
  else
    echo "Starting the MT5 bridge on 127.0.0.1:$BRIDGE_PORT (log: runtime/bridge.log)..."
    MT5_BRIDGE_TOKEN="$(envval MT5_BRIDGE_TOKEN)" "$WINE" "$WIN_PY" "Z:$ROOT/aibot/mt5_bridge_server.py" \
      --port "$BRIDGE_PORT" >> runtime/bridge.log 2>&1 &
    bridge_pid=$!
    for _ in $(seq 1 60); do port_open "$BRIDGE_PORT" && break; sleep 1; done
    port_open "$BRIDGE_PORT" || { echo "The MT5 bridge did not start; see runtime/bridge.log."; exit 1; }
  fi
fi

args=(-m aibot.app)
[ "${1:-}" != "--autostart" ] || args+=(--autostart)
"$VPY" "${args[@]}" &
app_pid=$!
caffeinate -i -w "$app_pid" &             # keep the Mac awake while the bot runs
set +e
# Watch the bridge too: if it dies, exit so launchd (KeepAlive) restarts the whole stack.
while kill -0 "$app_pid" 2>/dev/null; do
  if [ -n "$bridge_pid" ] && ! kill -0 "$bridge_pid" 2>/dev/null; then
    echo "The MT5 bridge exited; stopping the bot (see runtime/bridge.log)."
    exit 1
  fi
  sleep 5
done
wait "$app_pid"
rc=$?
app_pid=""
exit "$rc"
