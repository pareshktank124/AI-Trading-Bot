# Mac support: design

Date: 2026-12-22 · Branch: `jeets-personal` (based on `risk-guards-and-journal`)

## Intent
Run the whole bot on Jeet's Mac (Apple Silicon, macOS 27) against the official MetaTrader 5 for Mac app, with the
same features and safety as on Windows: real MT5 data and orders in observe/demo/live, the dashboard, risk limits,
trailing stop, journal, and auto-start at login.

## The constraint
The `MetaTrader5` Python package exists only for Windows. MetaTrader 5 for Mac is the Windows terminal running inside a
bundled Wine (`/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin/wine`, x86_64 under Rosetta), with its
Wine prefix at `~/Library/Application Support/net.metaquotes.wine.metatrader5`.

## Approaches
- **A. Bridge (chosen by the user).** A small Windows-Python helper runs inside MT5's Wine prefix and forwards calls to
  the terminal; the bot runs as a normal macOS Python app and talks to the helper over localhost.
- B. Run the whole bot under Wine with Windows Python. Less code, but everything (TLS, threads, HTTP server) runs
  through Wine + Rosetta: slower and harder to debug.

## Goals
- `./run.sh` on a Mac does everything `run.ps1` does on Windows: venv, dependencies, `.env`, start the bridge, start the
  app. Preview mode works with no MT5 at all.
- `scripts/mac_setup.sh`: one-time install of Windows Python (embeddable 3.11, 64-bit) + `MetaTrader5` + `numpy` into
  the MT5 Wine prefix (folder `C:\aibot-python`). Idempotent.
- `scripts/install_launchd.sh` / `uninstall_launchd.sh`: start at login (LaunchAgent), restart on failure, keep the Mac
  awake while running (`caffeinate -i`).
- Windows behaviour unchanged.

## Design
- **`aibot/mt5_bridge_server.py`** (runs under Wine Python; stdlib + MetaTrader5 only). Listens on `127.0.0.1` only,
  default port 8766 (`MT5_BRIDGE_PORT`). Newline-delimited JSON requests `{"token", "fn", "args", "kwargs"}`; the token
  (`MT5_BRIDGE_TOKEN`, random, generated into `.env` by `run.sh`) is checked with `hmac.compare_digest`; a wrong token
  closes the connection. Only an allow-list of functions is callable (the ones the bot uses: initialize, shutdown,
  last_error, terminal_info, account_info, symbol_info, symbol_info_tick, symbol_select, copy_rates_from_pos,
  positions_get, orders_get, history_deals_get, order_calc_profit, order_check, order_send, version). A `__constants__`
  request returns every UPPER_CASE integer constant of the module. Results are serialised: namedtuple → object with
  fields, tuple/list → list, numpy structured array → list of row objects, datetime args/results tagged; exceptions
  come back as an error message.
- **`aibot/mt5_bridge.py`** (`BridgeMT5`, runs on macOS). Looks like the `MetaTrader5` module: constants fetched once
  at connect, `getattr` for functions sends a request; objects come back as `SimpleNamespace`, rates as a list of
  dicts (already accepted by `to_candles`). One connection guarded by a lock, reconnects once on a broken socket;
  a failure raises like a normal MT5 call (the engine already catches those and fails closed). Timeout 30 s.
- **`app.build_mt5`**: on macOS (or when `MT5_BRIDGE=1`), non-preview modes use `BridgeMT5`, then `initialize(path)`
  where `MT5_PATH` is the Windows path inside Wine (default `C:\Program Files\MetaTrader 5\terminal64.exe`).
- `LockedMT5`, the executor, guards and trailing stop are untouched: they already work through an injected mt5 object.

## Anti-goals
- The bridge reachable from the network, or callable without the token.
- Arbitrary function calls through the bridge.
- Any change to Windows behaviour or to trading logic.

## Tests (macOS-native, no Wine needed)
- Run the real bridge server in-process against `MockMT5` and drive it with `BridgeMT5`: constants, namedtuples,
  rates, datetimes, None results, errors; wrong token refused; non-allow-listed function refused; binds 127.0.0.1 only.
- Full pipeline test (`make()` style) through the bridge: a scan opens a trade, the trailing stop moves it.
- Manual end-to-end on this Mac: setup script, bridge under Wine with the real terminal (needs MT5 open and signed in).

## Calls made by the designer
- Own stdlib bridge instead of a third-party package (mt5linux/RPyC): no new dependencies, token auth, allow-list.
- Embeddable Python 3.11 in the prefix (deterministic, no installer under Wine).
- Port 8766, token in `.env`, Windows Python at `C:\aibot-python`.
