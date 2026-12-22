#!/bin/bash
# Shared macOS paths for the Ai Bot scripts. Sourced by run.sh and mac_setup.sh (running it alone does nothing).
MT5_APP="${MT5_APP:-/Applications/MetaTrader 5.app}"
WINE="$MT5_APP/Contents/SharedSupport/wine/bin/wine"
export WINEPREFIX="${WINEPREFIX:-$HOME/Library/Application Support/net.metaquotes.wine.metatrader5}"
export WINEDEBUG="${WINEDEBUG:--all}"
WIN_PY_DIR="$WINEPREFIX/drive_c/aibot-python"      # C:\aibot-python inside Wine
WIN_PY="$WIN_PY_DIR/python.exe"
PY_EMBED_VERSION="3.11.9"
