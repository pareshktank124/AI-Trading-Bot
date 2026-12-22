# Ai Bot by Ritish Labs

A Windows-local AI trading app for MetaTrader 5. It attaches to your **already signed-in MT5 terminal**, scans 12
instruments on a schedule, and asks DeepSeek three questions per scan: what the news says, whether the chart has a
setup, and whether to act on it. Python code then checks every answer, sizes the trade, enforces the risk limits,
sends the order with a broker-side stop and target, and manages the stop while the trade is open.

Dashboard: `http://127.0.0.1:8765` (loopback only; never expose it to a network).

> Trading is risky and a model can be wrong. Test in `preview`, then `observe`, then a **demo** account for a good while
> before considering `live`. Nothing here is financial advice.

---

## What's new in this version

This release is about **cutting the losses that destroy accounts** and **measuring which trades actually win**.

| Feature | What it does | Where |
|---|---|---|
| Lower default risk | 1 % of balance per trade (was 5 %); the dashboard allows at most 2 % (was 10 %). | `config.py` |
| Position and risk caps | At most 3 bot trades open at once, and at most 3 % of balance at risk across all of them. | `risk_guard.py` |
| Currency stacking guard | At most 2 % net risk on any one currency or asset. Long EURUSD + long GBPUSD + long AUDUSD is really one big USD short; the third trade is now blocked. Trades that *reduce* the exposure are allowed. | `risk_guard.py` |
| Daily loss stop | When equity falls 3 % below the UTC day's starting equity, no new trades until 00:00 UTC. Survives restarts. One Telegram alert. | `risk_guard.py` |
| News blackout | No new entries from 15 min before to 15 min after high-impact economic releases for the instrument's currencies. If the calendar is missing or stale, new entries are blocked rather than allowed. | `risk_guard.py`, `news.py` |
| Break-even + trailing stop | Once a trade is 0.5 ATR in profit, its stop moves to break-even; then it trails 1 ATR behind price and only ever tightens, locking in profit. Checked every 5 seconds. | `trailing.py` |
| Trade journal and scorecard | Every setup the AI proposes is recorded and scored (win, loss, expired) in R, with the fixed stop and with the trailing rule, split into traded / not traded and per instrument. | `journal.py` |
| Faster scans | News sources are fetched in parallel, and instruments that can't trade are dropped **before** the AI calls (smaller requests, no extra calls). | `news.py`, `engine.py` |
| macOS support | Runs natively on a Mac with MetaTrader 5 for Mac, through a small token-protected bridge that runs inside MetaTrader's Wine. `./run.sh` launcher and a login LaunchAgent. See **macOS**. | `mt5_bridge*.py`, `run.sh`, `scripts/` |
| Dashboard panels | "Risk limits" (positions, open risk, exposure bars, today's P&L vs the stop, blackouts, stops locked) and "Signal scorecard". | `static/` |

Closing a position is **never** blocked by any of these limits, and every limit fails closed: an error or missing data
blocks the new entry and says why. The full design and plan are in `docs/superpowers/`.

---

## How it works

```
every scan (default 15 min)
  1. Eligibility (Python)        quote fresh? enough candles? weekend rules?     → none eligible: 0 AI calls
  2. Risk limits (Python)        daily stop, news blackout, caps                  → blocked instruments dropped
  3. News Analyst   (DeepSeek)   calendar, yields, headlines → bias per instrument
  4. Indicators     (Python)     EMA 20/50/200, RSI 14, ATR 14, levels
  5. Technical Analyst (DeepSeek) LONG / SHORT / WAIT with entry, stop, target    → Python validates
  6. Risk Manager   (DeepSeek)   OPEN / KEEP / CLOSE / REVERSE / SKIP             → only if a valid setup exists
  7. Execution      (Python)     re-check everything, size, risk limits, send with SL/TP
  8. Journal        (Python)     record valid setups; score earlier ones on new candles

every 5 seconds
  account refresh, daily-stop check, break-even / trailing stop on open bot trades
```

At most three AI calls per scan. Everything that touches money (sizing, limits, order checks, stop changes) is
deterministic Python.

### Scan steps in detail
1. **Eligibility first** (before any news or AI call): on Saturday/Sunday UTC only BTCUSD and ETHUSD; weekdays need a
   fresh quote (≤ 90 s), enough closed candles (200 M15 / 21 D1) and a resolvable symbol. Skipped instruments stay
   visible with the reason.
2. **Risk limits**: an instrument with no open bot trade that couldn't open one anyway (daily stop, news blackout, caps)
   is dropped and shown as "Blocked: …". Instruments with an open bot trade always go through, so they can be closed.
3. **News Analyst** (1 call): Forex Factory weekly calendar, FRED 2y/10y yields, GDELT, Fed, ECB and EIA feeds, each
   cached and failing independently, fetched in parallel. All providers down = the scan stops at the news stage.
   Unavailable or malformed model output is shown as UNAVAILABLE, never as NEUTRAL.
4. **Indicators**: EMA 20/50/200, Wilder RSI 14 and ATR 14 on closed M15 candles (the forming candle is excluded), daily
   SMA 20, swings, ATR clusters, pivots, support/resistance.
5. **Technical Analyst** (1 call): Python rejects non-finite prices, stops or targets on the wrong side, entries far from
   the live quote, and reward:risk below 1.5. Confidence is optional and labelled "AI estimate".
6. **Risk Manager** (1 call, only if a valid setup exists): validated against the bot's actual positions. Missing or
   invalid decisions send no order.
7. **Execution**: re-checks account, mode, permissions, weekend and quote freshness; re-reads positions and pending
   orders; protects manual and other-strategy trades (everything is scoped to your magic number and exact tickets;
   netting accounts with foreign exposure on the symbol are skipped); checks drift, stop distance and tick size; sizes
   with `order_calc_profit` (balance × risk %, rounded **down** to the volume step; if the minimum lot would exceed the
   risk, skip); re-checks the risk limits with the real order size; runs `order_check`; sends with broker-side SL/TP;
   classifies the result. Timeouts and unknown results are never retried: the symbol is blocked for an hour and you are
   told to verify in MT5. A reversal closes first, confirms flat, then opens.

**Pause** blocks any order not yet sent by an in-flight scan at its next execution check (a request already at MT5 can
still fill). A manual **Run scan** started after pausing runs normally.

---

## Quick start (Windows, 64-bit Python 3.8–3.14)
```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```
The launcher creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env` and starts the app. Open
<http://127.0.0.1:8765>. A fresh install runs in **preview** mode (synthetic data, local stand-in model, mock broker, no
credentials). Press **Start scheduler** or **Run scan**, or switch to **Sim** and press **Run simulation**.

## macOS
MetaTrader's Python package exists only for Windows, and MetaTrader 5 for Mac is the Windows terminal inside a bundled
Wine. So on a Mac the bot runs natively and reaches the terminal through a small **bridge**
(`aibot/mt5_bridge_server.py`) that runs under Windows Python inside MetaTrader's Wine folder. The bridge listens on
`127.0.0.1:8766` only, requires the random `MT5_BRIDGE_TOKEN` that `run.sh` writes into `.env`, and only offers the 16
MetaTrader functions the bot uses. Everything else (dashboard, AI, risk limits, trailing stop, journal) is the same code.

1. Install **MetaTrader 5 for Mac** from metatrader5.com, open it once, sign in to your broker account (demo first) and
   turn on **Algo Trading** (*Tools > Options > Expert Advisors > Allow algorithmic trading*, and the toolbar button).
2. One-time setup (downloads Windows Python 3.11 and the MetaTrader5 package into `C:\aibot-python` inside Wine):
   ```bash
   scripts/mac_setup.sh
   ```
3. Run it:
   ```bash
   ./run.sh                # or ./run.sh --autostart to start scanning immediately
   ```
   `run.sh` creates `.venv` with your `python3`, installs `requirements.txt`, creates `.env` and the bridge token,
   and, unless `BOT_MODE=preview`, opens MetaTrader 5 and starts the bridge (log: `runtime/bridge.log`). It keeps the
   Mac awake while the bot runs (`caffeinate`) and stops the bridge when the bot exits.
4. Start at login (optional):
   ```bash
   scripts/install_launchd.sh --autostart     # remove with scripts/uninstall_launchd.sh
   ```
   macOS protects Documents, Desktop and Downloads from background jobs. If the project lives there and the log
   (`runtime/launchd.out.log`) shows "Operation not permitted", move the folder elsewhere (e.g. `~/AiBot`) or allow
   `/bin/bash` under *System Settings > Privacy & Security > Full Disk Access*.

On macOS `MT5_PATH` is the Windows path inside Wine; the default `C:\Program Files\MetaTrader 5\terminal64.exe`
matches a standard install. If the bridge is down, the dashboard shows MT5 as disconnected and no trades are placed.
Keep the Mac awake and on power: like on Windows, the trailing stop only works while the bot runs.

## Configure
Secrets and machine settings go in `.env`:

| Variable | Meaning |
|---|---|
| `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL` | Key and model. Default model `deepseek-flash`. |
| `DEEPSEEK_API_BASE` | Optional API base URL. Without it, the bot uses `DEEPSEEK_URL` in `config.py`, which is currently a third-party router (`api.tokenrouter.com`); point it at the provider you trust with your key. |
| `MT5_PATH` | Install folder, `terminal64.exe`, or the exe path without `.exe`. |
| `BOT_MODE` | `preview` (default) / `observe` (real MT5 + DeepSeek, **no orders**) / `demo` / `live`. |
| `BOT_MAGIC`, `BOT_PORT` | Magic number identifying this bot's trades; dashboard port (default 8765). |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Optional alerts. |
| `MT5_BRIDGE`, `MT5_BRIDGE_PORT`, `MT5_BRIDGE_TOKEN` | macOS only: use the bridge (default on macOS), its port (8766) and its token (created by `run.sh`; keep it secret). |

MT5 passwords, logins and server names are **not** configured: the bot uses the terminal's signed-in session.
Everything else (scan interval, risk, the limits below, symbol aliases, weekend symbols, news URLs) lives in
`aibot/config.py`. The dashboard can change the interval (down to 1 minute) and the risk per trade; both apply from the
next scan.

### Modes and account safety
- `preview`: synthetic everything. `observe`: real data and AI, never sends orders (good for building journal data
  safely). `demo` requires a demo account, `live` a real one; a mismatch blocks orders and says why.
- Execution binds to the first account + server verified in the process. If the terminal later switches account, order
  submission **pauses and reports it** until you restart the app. The trailing stop also stops touching positions.

### MT5 terminal settings
1. Sign in to the broker account in MT5 and leave the terminal running.
2. Toolbar **Algo Trading** button on (green).
3. *Tools > Options > Expert Advisors*: tick **Allow algorithmic trading**. If orders or stop changes fail with
   "AutoTrading disabled", re-check these.
4. Add the symbols to Market Watch (the bot also calls `symbol_select`).

### Symbol mapping
`BROKER_SYMBOLS` in `config.py` maps each canonical name to broker symbols, tried in order. Defaults are Exness-style
(`EURUSDm` … `USTECm`). If none exists, the dashboard shows "No broker symbol found (tried …)". Edit for your broker.

### Broker server time (important for stale-quote checks and journal scoring)
MT5 tick and candle times use broker server time. Set `BROKER_UTC_OFFSET_HOURS` in `config.py` (e.g. `3` for GMT+3, `0`
for Exness) and update it if your broker's DST changes. With `None` the app auto-detects the offset from a live quote at
start-up (whole hours from −3 to +4, 3 consecutive hourly agreements to adopt a change). A frozen-feed check (a tick
that stops changing for more than 90 s) runs independently. Auto-detect can't know the truth if the terminal starts
with an already-stale feed; set the offset explicitly.

---

## Risk limits
Enforced in Python, all in `aibot/config.py`. They only ever block **new entries**. Any error or missing input blocks
the entry and says why.

| Setting | Default | What it does |
|---|---|---|
| `RISK_PERCENT` / `MAX_RISK_PERCENT` | 1 % / 2 % | Risk per trade (entry to stop) and the dashboard maximum. |
| `MAX_OPEN_POSITIONS` | 3 | Bot positions open at once. |
| `MAX_TOTAL_RISK_PERCENT` | 3 % | Open risk summed across bot positions, measured from the current price to each stop. A stop already locked in profit counts 0. |
| `MAX_CURRENCY_RISK_PERCENT` | 2 % | Net risk on one currency or asset group (`EXPOSURE`). Gold, crypto (BTC and ETH as one group), oil and Nasdaq are their own groups. A trade that reduces net exposure is allowed. |
| `DAILY_LOSS_STOP_PERCENT` | 3 % | Equity this far below the UTC day's start → no new trades until 00:00 UTC. Stored in `runtime/risk_state.json` per mode and account. |
| `NEWS_BLACKOUT_MINUTES_BEFORE` / `_AFTER` | 15 / 15 | Window around high-impact Forex Factory events for the instrument's currencies (`NEWS_CURRENCIES`; gold, crypto, oil and Nasdaq follow USD; "All" events apply to everything). |
| `CALENDAR_MAX_AGE_HOURS` | 12 | Calendar missing, empty, unreadable or older than this → new entries blocked. |

A bot position without a stop loss blocks all new entries until it has one.

## Break-even and trailing stop
Every 5 seconds, with no AI call, the bot checks its own open positions:
- once a trade is **0.5 ATR** in profit (`TRAIL_START_ATR`; ATR 14 on M15), its stop moves to entry ± the current
  spread, so the worst case is about break-even;
- after that the stop follows **1 ATR** behind price (`TRAIL_DISTANCE_ATR`), moving only when it improves by at least
  0.1 ATR (`TRAIL_MIN_STEP_ATR`).

Rules it never breaks: a stop is only tightened (never loosened), never placed on the wrong side of price or inside the
broker's minimum distance, and trades the bot didn't open are never touched. While the spread is abnormally wide (over
0.25 ATR, `TRAIL_MAX_SPREAD_ATR`, e.g. at news or rollover) it waits. After the broker rejects a stop change it waits
60 s before trying that trade again. It runs in demo, live and preview, not in observe, and only on the verified
account. Telegram sends one "Profit locked" message per trade.

MT5 has no server-side trailing stop through its API, so trailing only happens **while the bot is running**. If the
PC or the bot stops, the last stop it set stays with the broker.

## Trade journal
Every valid LONG/SHORT setup the model proposes is stored in `runtime/journal.sqlite3`, whether it was traded or not,
and scored on later closed M15 candles:
- **WIN** if the target is reached, **LOSS** if the stop is (both in one candle counts as a loss), **EXPIRED** after
  48 h (`SIGNAL_MAX_HOURS`) with the partial result. Shorts include the spread.
- Each setup is also replayed with the break-even + trailing rule.
- Setups whose candle history doesn't reach back to the signal (e.g. the bot was off for days) are excluded.
- One open setup per instrument, direction and mode at a time, so repeated scans don't count the same idea twice.

Scores are simulated from candles, not broker fills. The trailing replay is a 15-minute approximation of the
5-second rule and is slightly optimistic.

### Reading the scorecard
Results are in **R**: one R is the distance from entry to the original stop. A win at a 2.4 R target is +2.4 R, a stop-out
is −1 R. The scorecard shows, for the current mode:

| Column | Meaning |
|---|---|
| Scored | Setups with a final result (open ones are counted separately below the table). |
| Win rate | Share of scored setups that won. A low win rate can still be profitable if wins are large. |
| Avg R | Average result per setup: the **expectancy**. Above 0 means the setups make money on average, before costs. |
| Total R | Sum of all results. Multiply by your risk per trade for a rough money figure (at 1 % risk, +10 R ≈ +10 %). |
| Trail avg R / total R | The same setups scored with the trailing rule. If these beat Avg R / Total R, trailing is helping. |

Rows: **All setups**, **Taken** (orders that filled), **Not taken** (skipped, blocked or observe-only), then each
instrument. "Not taken" beating "Taken" means the Risk Manager or the limits are filtering out good setups; an
instrument with negative Avg R over many setups is a candidate to drop. Judge only on enough data: a handful of
setups says very little; wait for dozens per instrument.

---

## Telegram
1. Create a bot with @BotFather and put the token in `TELEGRAM_BOT_TOKEN`.
2. Open the bot in Telegram and tap **Start**. Find your chat ID (e.g. message @userinfobot) and set `TELEGRAM_CHAT_ID`.
3. Restart. `/start` from the configured chat gets a confirmation; other chats are ignored.

Alerts (DEMO/LIVE labelled) are sent from a background queue: confirmed fills, confirmed closes, "Profit locked" when a
trade's stop first reaches break-even, and "Daily loss stop" when it triggers. Rejected or uncertain orders never produce
a success alert. Preview and Sim never send alerts. "Chat not found" means the bot was never started in Telegram or the
chat ID is wrong.

## Background operation
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_task.ps1 -AutoStart   # starts at sign-in, scans automatically
powershell -ExecutionPolicy Bypass -File .\scripts\uninstall_task.ps1
```
The task runs with no time limit, restarts after failure, and a second start exits immediately (single-instance guard).
It survives closing the dashboard and locking Windows. MT5 needs your **signed-in desktop session** and the PC must stay
awake (disable sleep); this matters more now, because the trailing stop only works while the bot runs.

## Dashboard
- **Real / Sim switch**: Real shows the configured bot and MT5 data. Sim is a separate scripted playback on mock data
  that never calls DeepSeek, MT5 or Telegram and never touches the risk state or journal.
- **Account**, **controls**, **pipeline** (the four stages of the current scan), **watchlist**, **trade brief** (chart,
  RSI, news / technical / risk reasoning; arrows or Left/Right keys cycle the 12 instruments), **positions** and the
  **activity log**.
- **Risk limits** (Real only): positions and open risk against their caps, net exposure bars per currency, today's P&L
  against the daily stop, calendar age, blackouts in the next 3 h, and how many stops are locked in profit.
- **Signal scorecard** (Real only): see *Reading the scorecard*.

## Files the bot writes (`runtime/`, git-ignored)
| File | Contents |
|---|---|
| `app.log` | Rotating application log. |
| `audit.jsonl` | One line per scan: timestamps, per-instrument reasoning, decisions and broker outcomes (secrets redacted). |
| `risk_state.json` | Daily loss stop state per mode and account. |
| `journal.sqlite3` | Every recorded setup and its scores. |

## Project layout
| Path | Role |
|---|---|
| `aibot/app.py` | Entry point: builds everything for the chosen mode, starts the dashboard and background threads. |
| `aibot/engine.py` | The scan pipeline, scheduler, 5-second account loop, dashboard state. |
| `aibot/agents.py` | DeepSeek client, the three prompts, and validation of every model answer. |
| `aibot/market_data.py`, `aibot/market.py` | MT5 data, server-time handling, quote freshness; indicators and levels. |
| `aibot/news.py` | News providers (parallel, cached, fail independently). |
| `aibot/mt5_exec.py` | Order checks, sizing, sending, closing, reversals. |
| `aibot/mt5_bridge_server.py`, `aibot/mt5_bridge.py` | macOS: bridge server (runs under Wine) and the client that stands in for the MetaTrader5 package. |
| `aibot/risk_guard.py` | Risk limits, daily loss stop, news blackout. |
| `aibot/trailing.py` | Break-even and trailing stop. |
| `aibot/journal.py` | Trade journal and scoring. |
| `aibot/server.py`, `aibot/static/` | Local dashboard (stdlib HTTP server; all values rendered as text). |
| `aibot/telegram_alerts.py` | Telegram queue and `/start` handling. |
| `aibot/simulation.py`, `aibot/mock_mt5.py` | Sim view and the mock broker used by preview and tests. |
| `aibot/config.py`, `aibot/settings.py` | Operator defaults; `.env` loading. |
| `run.ps1`, `scripts/*.ps1` | Windows launcher and Task Scheduler install/uninstall. |
| `run.sh`, `scripts/*.sh` | macOS launcher, one-time Wine setup, LaunchAgent install/uninstall. |
| `docs/superpowers/` | Design and implementation plan for this release. |

## Tests
```powershell
.\.venv\Scripts\python -m pytest tests -q
```
140 passing tests on a mock MT5: eligibility, stale and frozen quotes, zero-AI scans, model-output validation, sizing,
duplicate and netting protection, account switch, reversals, unknown outcomes, pause, risk limits, daily stop, news
blackout, trailing stop, journal scoring, Telegram formatting and authorization, Sim isolation, HTTP guards and secret
leakage. The dashboard navigation helper is tested with Node if it is installed.

## Known limitations
- Trailing only works while the bot is running.
- Journal scores are candle simulations, not fills; the trailing replay is slightly optimistic.
- The daily stop counts withdrawals as losses, and on a mid-day start it uses the first equity it sees as the day's start.
- The economic calendar is Forex Factory's "this week" file, so early events of next week appear only once it rolls over.
- Not yet verified against a live MT5 terminal for this release; run it on demo first.

## Migrating to another PC
Copy the folder (without `.venv`, `.env`, `runtime`), recreate `.env`, run `run.ps1`, re-run `install_task.ps1`, and
re-check the MT5 Algo Trading settings, symbol aliases and `BROKER_UTC_OFFSET_HOURS`. Copy `runtime/journal.sqlite3` too
if you want to keep the scorecard history. A new account binds on first start.
