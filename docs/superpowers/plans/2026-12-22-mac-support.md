# Mac Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the bot natively on macOS against MetaTrader 5 for Mac through a localhost bridge running under the app's bundled Wine.

**Architecture:** `aibot/mt5_bridge_server.py` (standalone, Windows Python under Wine) exposes an allow-listed set of MetaTrader5 functions over token-authenticated newline-delimited JSON on 127.0.0.1. `aibot/mt5_bridge.py` `BridgeMT5` mimics the `MetaTrader5` module on macOS. `app.build_mt5` picks it on macOS. Shell scripts handle setup, launch and launchd.

**Tech Stack:** Python 3.8+ stdlib (`socketserver`, `socket`, `json`, `hmac`, `secrets`), bash, Wine 11 bundled with MetaTrader 5.app, Windows embeddable Python 3.11 + `MetaTrader5` + `numpy` inside the Wine prefix.

**Spec:** `docs/superpowers/specs/2026-12-22-mac-support-design.md`

## Global Constraints
- No new third-party dependencies on the macOS side.
- `aibot/mt5_bridge_server.py` imports nothing from `aibot` (it runs under a different Python) and must work on Python 3.8–3.13.
- Bridge binds `127.0.0.1` only; default port 8766 (`MT5_BRIDGE_PORT`); token `MT5_BRIDGE_TOKEN` checked with `hmac.compare_digest`.
- Allow-list: initialize, shutdown, last_error, version, terminal_info, account_info, symbol_info, symbol_info_tick, symbol_select, copy_rates_from_pos, positions_get, orders_get, history_deals_get, order_calc_profit, order_check, order_send.
- `order_send` is **never retried** by the client (a retry could duplicate an order).
- Windows behaviour unchanged; trading logic unchanged.
- Wine paths: app `/Applications/MetaTrader 5.app`, wine `Contents/SharedSupport/wine/bin/wine`, prefix `~/Library/Application Support/net.metaquotes.wine.metatrader5`, Windows Python `C:\aibot-python\python.exe`, terminal `C:\Program Files\MetaTrader 5\terminal64.exe`.
- Test command: `python -m pytest tests -q -p no:cacheprovider`.

## Review Focus
1. Bridge not running when the app starts or while it runs → app keeps running, dashboard shows MT5 disconnected, entries fail closed, no crash. (Task 1 `test_unreachable_bridge_raises_cleanly`, Task 2 `test_engine_survives_bridge_down`)
2. Bridge restarted mid-run (broken socket) → next read-only call reconnects once and succeeds; `order_send` raises instead of retrying. (Task 1 `test_reconnects_once_for_reads_never_for_order_send`)
3. Large responses (300 M15 bars) → framing handles long lines. (Task 1 `test_rates_round_trip`)
4. Two threads calling at once → responses never cross. (Task 1 `test_concurrent_calls_do_not_interleave`)
5. Garbage, oversized, or wrong-token request → that connection gets an error and closes; the server keeps serving others. (Task 1 `test_bad_requests_refused_server_survives`)

---

### Task 1: Bridge server and client

**Files:**
- Create: `aibot/mt5_bridge_server.py`, `aibot/mt5_bridge.py`
- Test: `tests/test_bridge.py`

**Interfaces:**
- Server: `serve(mt5_module, token: str, host="127.0.0.1", port=8766) -> socketserver.ThreadingTCPServer` (not started; caller runs `serve_forever`), `main(argv=None)` (imports `MetaTrader5`, reads `MT5_BRIDGE_TOKEN` env, `--port`). Calls into `mt5_module` are serialised by one lock. Request line ≤ 4 MiB.
- Wire: request `{"token", "fn", "args", "kwargs"}` + `\n`; response `{"ok": true, "result": ...}` or `{"ok": false, "error": str}` + `\n`. `fn == "__constants__"` → `{name: int}` for every UPPER_CASE int attribute.
- Encoding (both directions): datetime → `{"__dt__": iso}`; namedtuple (`_asdict`) or SimpleNamespace → `{"__ns__": {...}}`; numpy structured array (`dtype.names`) → `{"__rows__": [{...}]}`; numpy scalar → `.item()`; tuple/list → list; dict → dict.
- Client: `class BridgeMT5(host="127.0.0.1", port=8766, token="", timeout=30)`; `__getattr__` returns UPPER_CASE constants (server values after first connect, `MockMT5` class values as fallback) or a callable for allow-listed names (others → `AttributeError`). Decoding: `__ns__` → SimpleNamespace, `__rows__` → list of dicts, list → tuple, `__dt__` → aware datetime. Errors raise `BridgeError(RuntimeError)`. A connection failure on a read-only call closes, reconnects once and retries; on `order_send`/`order_check` it raises.

- [ ] **Step 1: Write failing tests** (fixture: `serve(MockMT5(...), "tok", port=0)` in a thread; client on its port):
  - `test_constants_and_objects_round_trip`: `c.ORDER_TYPE_BUY == 0`, `c.TRADE_ACTION_SLTP == 6`; `c.account_info().balance == 10000`; `c.symbol_info("EURUSDm").digits == 5`; `c.positions_get()` is a tuple.
  - `test_rates_round_trip`: `c.copy_rates_from_pos("EURUSDm", c.TIMEFRAME_M15, 1, 300)` → 300 dicts with `time/open/high/low/close/tick_volume`; `to_candles` accepts it.
  - `test_order_send_dict_and_datetime_args`: `order_send({...TRADE_ACTION_DEAL...})` opens a mock position visible through `positions_get`; `history_deals_get(datetime, datetime)` returns a tuple.
  - `test_none_result_and_server_error`: `symbol_info("NOPE") is None`; a server-side exception → `BridgeError` whose message names the exception type.
  - `test_wrong_token_and_non_allowlisted_refused`: wrong-token client → `BridgeError("…token…")`; `c.__getattr__("eval")`/`c.order_delete` → AttributeError; a raw request with `fn="__import__"` → `ok false`.
  - `test_binds_loopback_only`: `serve(...).server_address[0] == "127.0.0.1"`.
  - `test_unreachable_bridge_raises_cleanly`: client to a closed port → `BridgeError`, and `c.ORDER_TYPE_SELL == 1` still works (fallback).
  - `test_reconnects_once_for_reads_never_for_order_send`: kill the client socket; `account_info()` succeeds; kill again; `order_send(...)` raises `BridgeError` and the mock saw no order.
  - `test_concurrent_calls_do_not_interleave`: 8 threads × 20 calls of `symbol_info(sym)` each get their own symbol back.
  - `test_bad_requests_refused_server_survives`: raw socket sends `not json\n` → error + close; 5 MiB line → closed; afterwards a normal client still works.
- [ ] **Step 2: Run; expect FAIL** (modules missing).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: localhost MT5 bridge (server for Wine, client for macOS)`.

### Task 2: Use the bridge on macOS

**Files:**
- Modify: `aibot/settings.py` (`Settings.mt5_bridge: bool`, `bridge_port: int = 8766`, `bridge_token: str = ""`; env `MT5_BRIDGE` = "1"/"0" overrides the default `sys.platform == "darwin"`; token added to `secrets`), `aibot/app.py` (`build_mt5`), `.env.example`
- Test: `tests/test_bridge.py`, `tests/test_misc.py`

**Interfaces:**
- `build_mt5(s)`: preview → MockMT5 (unchanged). Else if `s.mt5_bridge`: no token → `SystemExit("MT5_BRIDGE_TOKEN is not set; run ./run.sh to create one.")`; `BridgeMT5("127.0.0.1", s.bridge_port, s.bridge_token)`; `initialize(path=s.mt5_path or WINE_TERMINAL)`; a `BridgeError` is logged ("MT5 bridge not reachable …") and the object is still returned. Else the Windows path, unchanged.

- [ ] **Step 1: Write failing tests**
  - `test_settings_bridge_defaults` (misc): with `environ={"MT5_BRIDGE": "1", "MT5_BRIDGE_TOKEN": "t"}` → `mt5_bridge` True, `bridge_token == "t"`, `"t" in s.secrets`; `MT5_BRIDGE=0` → False; `MT5_BRIDGE_PORT=abc` → 8766 plus a warning.
  - `test_full_cycle_through_bridge`: `make(mt5=BridgeMT5(...))` against a served MockMT5 sharing the test clock → a LONG EURUSD scan ends `FILLED`; after moving the mock quote 0.5 ATR into profit, `eng.refresh_account()` moves the stop.
  - `test_engine_survives_bridge_down`: engine over a `BridgeMT5` to a closed port → `refresh_account()` sets connection `disconnected`, `run_scan_blocking` finishes with no AI calls and no exception.
  - `test_build_mt5_requires_token`: `Settings(mode="demo", mt5_bridge=True)` → `build_mt5` raises SystemExit mentioning `MT5_BRIDGE_TOKEN`.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: use the MT5 bridge on macOS`.

### Task 3: Mac scripts and docs

**Files:**
- Create: `scripts/mac_env.sh` (shared paths), `scripts/mac_setup.sh`, `run.sh`, `scripts/install_launchd.sh`, `scripts/uninstall_launchd.sh`
- Modify: `README.md` (macOS section), `.env.example`
- Test: `tests/test_misc.py`

**Interfaces:**
- `mac_setup.sh`: idempotent. Skips if `wine python.exe -c "import MetaTrader5"` works. Else downloads `python-3.11.9-embed-amd64.zip` and `get-pip.py` into a temp dir, unzips to `drive_c/aibot-python`, enables `import site` in `python311._pth`, runs get-pip, `pip install MetaTrader5 numpy`, verifies the import.
- `run.sh [--autostart]`: `.venv` via `python3`, pip install when requirements change (stamp file), `.env` from example, generates `MT5_BRIDGE_TOKEN` (secrets.token_hex(24)) into `.env` if empty. If `BOT_MODE` isn't preview: checks the setup was done, opens MetaTrader 5 (`open -ga`), starts the bridge under Wine if the port isn't already listening (log `runtime/bridge.log`), waits ≤ 60 s for the port, kills the bridge on exit (trap). Runs `caffeinate -i .venv/bin/python -m aibot.app`.
- launchd: label `com.ritishlabs.aibot`, plist in `~/Library/LaunchAgents`, `RunAtLoad`, `KeepAlive {SuccessfulExit: false}`, `ThrottleInterval 30`, program `/bin/bash <repo>/run.sh --autostart` (or without `--autostart` when the flag isn't passed to the installer), logs `runtime/launchd.out.log`.

- [ ] **Step 1: Write failing test** `test_mac_scripts_present_and_valid`: each script exists, is executable, `bash -n` passes, contains no `\r`; `run.sh` mentions `caffeinate` and `MT5_BRIDGE_TOKEN`; README has a "macOS" section mentioning `./run.sh` and `scripts/mac_setup.sh`.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Write the scripts and docs.**
- [ ] **Step 4: Run full suite; expect PASS.** Smoke: `BOT_MODE=preview BOT_PORT=8799 ./run.sh` serves `/api/state`; stop it.
- [ ] **Step 5: Commit** `feat: macOS launcher, setup and launchd scripts`.

### Task 4: End-to-end on this Mac, then push

- [ ] **Step 1:** `scripts/mac_setup.sh` → ends with "MetaTrader5 package ready".
- [ ] **Step 2:** start the bridge under Wine with MetaTrader 5 open; from macOS Python, read-only checks through `BridgeMT5`: `initialize()`, `terminal_info()`, `account_info()` (report only account type, never the login), one `symbol_info_tick`, 300 M15 rates. No orders.
- [ ] **Step 3:** `BOT_MODE=observe` run of `./run.sh` for one scan if the terminal is signed in; otherwise report what the user must do (sign in).
- [ ] **Step 4:** full suite; `git push -u origin jeets-personal`.
