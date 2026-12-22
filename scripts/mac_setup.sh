#!/bin/bash
# One-time setup on macOS: installs Windows Python + the MetaTrader5 package inside MetaTrader 5 for Mac's Wine
# folder, so the MT5 bridge can run there. Safe to re-run. Usage: scripts/mac_setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/mac_env.sh

[ -x "$WINE" ] || { echo "MetaTrader 5 for Mac was not found at '$MT5_APP'. Install it from metatrader5.com first."; exit 1; }
[ -d "$WINEPREFIX/drive_c" ] || { echo "Open MetaTrader 5 once so it creates its Wine folder, then run this again."; exit 1; }
wpy() { "$WINE" "$WIN_PY" "$@"; }

if [ -f "$WIN_PY" ] && wpy -c "import MetaTrader5" >/dev/null 2>&1; then
  echo "MetaTrader5 package ready (already installed in C:\\aibot-python)."
  exit 0
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
echo "Downloading Windows Python $PY_EMBED_VERSION (embeddable, 64-bit) and pip..."
curl -fsSL -o "$tmp/py.zip" "https://www.python.org/ftp/python/$PY_EMBED_VERSION/python-$PY_EMBED_VERSION-embed-amd64.zip"
curl -fsSL -o "$tmp/get-pip.py" "https://bootstrap.pypa.io/get-pip.py"
mkdir -p "$WIN_PY_DIR"
unzip -oq "$tmp/py.zip" -d "$WIN_PY_DIR"
pth="$(ls "$WIN_PY_DIR"/python3*._pth | head -1)"
sed -i '' 's/^#[[:space:]]*import site/import site/' "$pth"       # let pip-installed packages load
cp "$tmp/get-pip.py" "$WIN_PY_DIR/get-pip.py"

echo "Installing pip, MetaTrader5 and numpy inside Wine (this takes a few minutes the first time)..."
wpy "C:/aibot-python/get-pip.py" --no-warn-script-location -q
wpy -m pip install --no-warn-script-location -q --disable-pip-version-check MetaTrader5 numpy
rm -f "$WIN_PY_DIR/get-pip.py"

ver="$(wpy -c "import MetaTrader5 as m; print(m.__version__)" 2>/dev/null | tr -d '\r')"
[ -n "$ver" ] || { echo "The MetaTrader5 package did not import under Wine. See the output above."; exit 1; }
echo "MetaTrader5 package ready ($ver) in C:\\aibot-python."
