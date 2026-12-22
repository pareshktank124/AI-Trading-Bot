#!/bin/bash
# Stop the Ai Bot LaunchAgent and remove it. Usage: scripts/uninstall_launchd.sh
set -euo pipefail
LABEL="com.ritishlabs.aibot"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Removed $LABEL. The bot no longer starts at login."
