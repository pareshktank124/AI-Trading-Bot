#!/bin/bash
# Start the Ai Bot automatically at login on macOS (a LaunchAgent), restarting it if it crashes.
# Usage: scripts/install_launchd.sh [--autostart] [--dry-run]
#   --autostart  also start the scheduler (scans) immediately
#   --dry-run    print the LaunchAgent instead of installing it
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
LABEL="com.ritishlabs.aibot"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
auto="" dry=""
for a in "$@"; do
  case "$a" in
    --autostart) auto="<string>--autostart</string>" ;;
    --dry-run) dry=1 ;;
    *) echo "Unknown option: $a"; exit 2 ;;
  esac
done
xml() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
R="$(xml "$ROOT")"
body="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$R/run.sh</string>$auto</array>
  <key>WorkingDirectory</key><string>$R</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$R/runtime/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$R/runtime/launchd.out.log</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
</dict>
</plist>"
if [ -n "$dry" ]; then printf '%s\n' "$body"; exit 0; fi
mkdir -p "$HOME/Library/LaunchAgents" runtime
printf '%s\n' "$body" > "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed $LABEL: the bot starts at login and restarts after a crash. Log: runtime/launchd.out.log"
echo "Remove it with scripts/uninstall_launchd.sh"
