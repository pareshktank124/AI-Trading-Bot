# Ai Bot by Ritish Labs

Windows-local AI trading app. It attaches to your **already signed-in MetaTrader 5** terminal, scans 12 instruments,
asks DeepSeek for news bias, technical setup and a risk decision, then lets deterministic Python code validate, size
and submit the order. Dashboard: `http://127.0.0.1:8765` (loopback only; never publish it).

> Trading is risky and a model can be wrong. Test in `preview`, then `observe`, then a **demo** account for a good while
> before considering `live`. Nothing here is financial advice.

## Quick start (Windows, 64-bit Python 3.8-3.14)
```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```
Open <http://127.0.0.1:8765>. A fresh install runs in **preview** mode (synthetic data, local stand-in model, mock broker,
no credentials). Press **Start scheduler** or **Run scan**, or switch to **Sim** and press **Run simulation**.

## Configure
Copy `.env.example` to `.env` (the launcher does this for you).

| Variable | Meaning |
|---|---|
| `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL` | Key and model. Default model `deepseek-flash` (DeepSeek's docs list `deepseek-flash` and `deepseek-v4-pro`). |
| `MT5_PATH` | Install folder, `terminal64.exe`, or the exe path without `.exe`. |
| `BOT_MODE` | `preview` (default) / `observe` (real MT5 + DeepSeek, **no orders**) / `demo` / `live`. |
| `BOT_MAGIC`, `BOT_PORT` | Magic number identifying this bot's trades; dashboard port (default 8765). |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Optional alerts. |

MT5 passwords, login numbers and server names are **not** configured: the bot uses the terminal's signed-in session.
Interval (15 min), risk (1 % of balance, dashboard maximum 2 %), the risk limits below, symbol aliases, weekend symbols and the Forex Factory URL live in `aibot/config.py`.
The dashboard can lower the interval to 1 minute and change risk; both apply from the next scan (risk is captured once per cycle).

### Modes and account safety
- `demo` requires a demo account, `live` a real one; a mismatch blocks orders and says why.
- Execution binds to the first account + server verified in the process. If the terminal later switches account, order
  submission **pauses and reports it** until you restart the app (a restart binds to the new account).

### MT5 terminal settings
1. Sign in to the broker account in MT5 and leave the terminal running.
2. Toolbar **Algo Trading** button on (green).
3. *Tools > Options > Expert Advisors*: tick **Allow algorithmic trading**. (Python-API orders need Algo Trading enabled;
   an "Allow external experts" style option may appear depending on build. If orders fail with "AutoTrading disabled", re-check these.)
4. Add the symbols to Market Watch (the bot also calls `symbol_select`).

### Symbol mapping
`BROKER_SYMBOLS` in `config.py` maps each canonical name to candidates, tried in order. Defaults are Exness-style
(`EURUSDm` ... `USTECm`). The first candidate found in your terminal is used; if none exists the dashboard shows
"No broker symbol found (tried ...)". Edit the list for your broker.

### Broker server time (important for stale-quote checks)
MT5 tick times use broker server time. Set `BROKER_UTC_OFFSET_HOURS` in `config.py` (e.g. `3` for GMT+3, `0` for Exness)
for the most reliable behaviour, and update it if your broker's DST changes. With `None` the app auto-detects the offset
from a live quote at start-up, only accepts whole-hour offsets from -3 to +4, and needs 3 consecutive hourly agreements
to adopt a change. A frozen-feed check (a tick that stops changing for more than 90 s) also runs independently of the offset.
Limitation: auto-detect cannot know the truth if the terminal starts with an already-stale feed; set the offset explicitly.

## How a scan works
1. **Eligibility first** (before any news or AI call): Saturday/Sunday UTC only BTCUSD and ETHUSD; weekdays need a fresh
   quote (<= 90 s), enough closed candles (200 M15 / 21 D1), and a resolvable symbol. If nothing qualifies: zero AI calls.
   Skipped instruments stay visible with the reason.
2. **News Analyst** (1 DeepSeek call): Forex Factory weekly calendar (scheduled events), FRED DGS2/DGS10 (published
   observations), GDELT, Fed, ECB and EIA feeds, each cached and failing independently. All providers down = the cycle
   stops at the news stage and says so. Unavailable/malformed model output is shown as UNAVAILABLE, never as NEUTRAL.
3. **Python indicators**: EMA 20/50/200, Wilder RSI 14 and ATR 14 on closed M15 candles (the forming candle is excluded),
   daily SMA 20, swings, ATR clusters, pivots, support/resistance.
4. **Technical Analyst** (1 call): LONG/SHORT/WAIT. Python rejects non-finite prices, wrong-side SL/TP, entries far from the
   live quote, and reward:risk below 1.5. Confidence is optional and always labelled "AI estimate".
5. **Risk Manager** (1 call, only if a valid setup exists): OPEN / KEEP / CLOSE / REVERSE / SKIP, validated against the
   bot's actual positions. Missing or invalid decisions send no order.
6. **Execution (Python only)**: re-checks account, mode, permissions, weekend and quote freshness, re-reads positions and
   pending orders, re-checks every risk limit with the real order size (see **Risk limits**), protects manual/other-strategy trades (everything is scoped to your magic number and exact tickets;
   netting accounts with foreign exposure on the symbol are skipped), checks drift, stop distance and tick size, sizes with
   `order_calc_profit` (balance x risk %, rounded **down** to the volume step, minimum lot above risk = skip), runs
   `order_check`, sends with broker-side SL/TP, and classifies the result. Timeouts/unknown results are never retried; the
   symbol is blocked for an hour and you are told to verify in MT5. Reversal closes first, confirms flat, then opens.

Between steps 1 and 2 the **risk limits** are checked: an instrument with no bot position that could not open a trade
anyway (daily stop, news blackout, position or risk caps) is dropped before the AI calls and shown as "Blocked: …".
News providers are fetched **in parallel**, so a slow source no longer delays the others.

## Risk limits
Enforced in Python, all in `aibot/config.py`. They only ever block **new entries**: closing a position and the closing
leg of a reversal are never blocked. Any error or missing input blocks the entry (fail closed) and says why.

| Setting | Default | What it does |
|---|---|---|
| `RISK_PERCENT` / `MAX_RISK_PERCENT` | 1 % / 2 % | Risk per trade (price to stop) and the dashboard maximum. |
| `MAX_OPEN_POSITIONS` | 3 | Bot positions open at once. |
| `MAX_TOTAL_RISK_PERCENT` | 3 % | Sum of open risk across bot positions, measured from the current price to each stop. A stop already in profit counts 0. |
| `MAX_CURRENCY_RISK_PERCENT` | 2 % | Net risk on one currency or asset group (`EXPOSURE`). Long EURUSD + long GBPUSD is a 2 % USD short, so a third USD short is blocked; a trade that reduces the net exposure is allowed. Gold, crypto (BTC and ETH as one group), oil and Nasdaq are their own groups. |
| `DAILY_LOSS_STOP_PERCENT` | 3 % | When equity is this far below the UTC day's starting equity, no new trades until 00:00 UTC. Kept in `runtime/risk_state.json` per mode and account, so a restart does not reset it. One Telegram alert (demo/live). |
| `NEWS_BLACKOUT_MINUTES_BEFORE` / `_AFTER` | 15 / 15 | No new entries around high-impact Forex Factory events for the instrument's currencies (`NEWS_CURRENCIES`; gold, crypto, oil and Nasdaq follow USD). |
| `CALENDAR_MAX_AGE_HOURS` | 12 | If the calendar is missing or older than this, new entries are blocked (the blackout can't be checked). |

A bot position with no stop loss blocks all new entries until it has one.

## Break-even and trailing stop
Every account refresh (5 s) the bot checks its own open positions, with no AI call:
- once a trade is **0.5 ATR** in profit (`TRAIL_START_ATR`, M15 ATR 14), its stop moves to entry ± the current spread,
  so the worst case is roughly break-even;
- after that the stop follows **1 ATR** behind price (`TRAIL_DISTANCE_ATR`), moving only when it improves by at least
  0.1 ATR (`TRAIL_MIN_STEP_ATR`).

A stop is only ever tightened: never loosened, never placed on the wrong side of price or inside the broker's minimum
distance, and trades the bot did not open are never touched. While the spread is abnormally wide (over 0.25 ATR,
`TRAIL_MAX_SPREAD_ATR`, e.g. at news or rollover) it waits instead of moving the stop, and after the broker rejects a
stop change it waits 60 s before trying that trade again. It runs in demo, live and preview, not in observe, and only
on the verified account. MT5 offers no server-side trailing stop through its API, so trailing only happens **while the
bot is running**; the last stop it set stays with the broker. Telegram sends one "Profit locked" message per trade.

## Trade journal
Every valid LONG/SHORT setup the model proposes is recorded in `runtime/journal.sqlite3`, whether it was traded or not,
and scored on later closed M15 candles:
- **WIN** if the target is reached, **LOSS** if the stop is (both in one candle counts as a loss), **EXPIRED** after
  48 h (`SIGNAL_MAX_HOURS`) with the partial result; shorts include the spread. Results are in R (multiples of the risk).
- Each setup is also replayed with the break-even + trailing rule, so the scorecard shows whether trailing helps.
- Setups whose candle history doesn't reach back to the signal (e.g. the bot was off for days) are excluded.

The dashboard scorecard splits results into all / taken / not taken and per instrument, for the current mode. Scores
are simulated from candles, not broker fills; the trailing replay is a 15-minute approximation of the 5-second rule.

**Pause** blocks any order not yet sent by an in-flight cycle at its next execution check (a request already at MT5 can still fill).
A manual **Run scan** started after pausing runs normally.

## Telegram
1. Create a bot with @BotFather, put the token in `TELEGRAM_BOT_TOKEN`.
2. Open the bot in Telegram and tap **Start**. Find your chat ID (e.g. message @userinfobot) and set `TELEGRAM_CHAT_ID`.
3. Restart. `/start` from the configured chat gets the confirmation reply; other chats are ignored.
Alerts are sent from a background queue only after MT5 confirms a fill (DEMO/LIVE labelled), and for confirmed closes.
Rejected or uncertain submissions never produce a success alert. Preview/Sim never send trade alerts. If Telegram says
"chat not found", the user must open the bot and tap Start, or the chat ID is wrong.

## Background operation
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_task.ps1 -AutoStart   # starts at sign-in, scans automatically
powershell -ExecutionPolicy Bypass -File .\scripts\uninstall_task.ps1
```
The task runs with no time limit, restarts after failure, and a second start exits immediately (single-instance guard).
It survives closing the dashboard and locking Windows. MT5 needs your **signed-in desktop session** and the PC must stay awake
(disable sleep). Logs: `runtime\app.log` (rotating). Audit trail: `runtime\audit.jsonl` (one line per cycle: timestamps,
per-instrument news/technical/risk reasoning, decisions and broker outcomes; secrets are redacted).

## Dashboard notes
Real / Sim switch: Real shows the configured bot and MT5 account data; Sim is a separate scripted playback on mock data
and never calls DeepSeek, MT5 or Telegram. Switching views does not start/pause the background scheduler (Sim says so).
The Real view also shows **Risk limits** (positions, open risk, net exposure bars, today's P&L against the daily stop,
calendar age, upcoming blackouts, how many stops are locked in profit) and the **Signal scorecard**.
Trade Brief arrows (and Left/Right keys) cycle all 12 instruments in watchlist order, wrapping at the ends.

## Tests
```powershell
.\.venv\Scripts\python -m pytest tests -q
```
Covers eligibility, stale/frozen quotes, zero-AI cycles, validation, sizing, duplicate/netting protection, account switch,
failed reversals, unknown outcomes, pause, risk limits, daily stop, news blackout, trailing stop, trade journal scoring,
Telegram formatting/authorization, Sim isolation, HTTP guards, and secret leakage,
using a mock MT5. The navigation helper is tested with Node if available.

## Migrating to another PC
Copy the folder (without `.venv`, `.env`, `runtime`), recreate `.env`, run `run.ps1`, re-run `install_task.ps1`, re-check the
MT5 Algo Trading settings, symbol aliases and `BROKER_UTC_OFFSET_HOURS`. A new account binds on first start.
