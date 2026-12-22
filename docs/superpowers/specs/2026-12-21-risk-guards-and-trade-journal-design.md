# Risk guards and trade journal: design

Date: 2026-12-21 · Branch: `risk-guards-and-journal`

## Intent

The bot (see `README.md`) lets DeepSeek propose trades and Python execute them. Today the only loss control is a
per-trade risk of 5 % of balance. Nothing stops it from stacking several trades that are really one bet (e.g. four
trades all short USD), from losing all day, or from entering seconds before a high-impact release. Separately, nothing
measures whether the model's setups actually win, so there is no evidence to improve profitability with.

This upgrade does two things:

1. **Cut the losses that destroy accounts**: portfolio-level risk caps, a per-currency exposure cap, a daily loss
   stop, and a news blackout, all enforced in deterministic Python.
2. **Measure which setups win**: a trade journal that records every valid setup the model proposes (traded or not)
   and scores it later against real candles, shown as a scorecard on the dashboard.

Profit improvements are the *next* project and will be driven by the journal's data.

## Goals

- Default risk per trade lowered to **1 %**; dashboard maximum lowered to **2 %**.
- At most **3** open bot positions at once.
- Total open risk across bot positions at most **3 %**.
- Net risk on any one currency/asset group at most **2 %**.
- **Daily loss stop**: when equity falls **3 %** below the UTC day's starting equity, no new entries until the next
  UTC day. Survives app restarts.
- **News blackout**: no new entries from **15 min before to 15 min after** a high-impact Forex Factory event for any
  of the instrument's currencies.
- Every limit lives in `aibot/config.py`.
- Instruments that cannot open a new trade are dropped **before** the AI calls (smaller, faster requests, no wasted
  calls). Every limit is re-checked right before an order is sent.
- News providers are fetched **in parallel** (today they are sequential: worst case ~7 × 15 s timeouts).
- Journal: every valid LONG/SHORT setup recorded with its levels and what happened to it (decision, execution
  status); scored as WIN / LOSS / EXPIRED against later closed M15 candles; scorecard per instrument and overall,
  split into "taken" vs "not taken".
- Dashboard shows the live risk state (positions, open risk, currency exposure, daily P&L vs stop, active/upcoming
  blackouts) and the scorecard.
- Telegram alert (demo/live only) once when the daily stop triggers.
- **Trailing stop (added 2026-12-22, user picked option A)**: once a bot trade is up **0.5 ATR**, its stop moves to
  break-even (entry ± current spread); after that the stop trails **1 ATR** behind price and only ever tightens.
  The journal scores every setup both ways (fixed stop and trailing) so the trailing rule's value is measured.

## Non-goals (later projects)

- Other position management: time stops, partial closes, pre-news or pre-weekend exits. (Break-even + trailing
  stop are now **in** scope, see Trailing stop.) Guards only ever block **new entries**; CLOSE and the closing leg
  of REVERSE are never blocked.
- Weekly loss stop, margin buffer checks, kill-switch buttons, persistent "uncertain order" blocks.
- Reconciling journal scores with actual MT5 fills / P&L.
- Changing prompts, adding timeframes, or other signal-quality work.

## Anti-goals (would make this a failure even if it works)

- A guard error or missing data that **allows** a trade. Every guard fails **closed** for new entries.
- A guard that blocks a **close**, trapping the account in a position.
- Slower scans, or extra AI calls.
- Simulation view touching the journal or risk state (Sim must stay isolated, as today).
- Secrets in any new file or response.

## Constraints

- Python 3.8+ standard library + existing deps only (numpy, certifi). SQLite via stdlib `sqlite3` is allowed.
- All MT5 access goes through the existing `LockedMT5` wrapper; must work with `MockMT5` in tests and preview mode.
- Existing tests keep passing (updated only where a default deliberately changed, e.g. risk %).
- Windows is the runtime; tests also run on macOS/Linux.

## Approaches considered

- **A. Python safety layer + journal that scores every setup (chosen by the user).** Deterministic, testable, gives
  dozens of data points a week even in `observe` mode.
- B. Same safety layer, journal only from real MT5 fills. Simpler, but no data in observe mode and only a few trades a
  week. Rejected: too slow to learn from.
- Telling the model about the limits in its prompt. Rejected: model output is untrusted.
- Broker-side daily stop via an MQL Expert Advisor. Rejected: different language/runtime, outside this app.

## Design

### New module `aibot/risk_guard.py`: `RiskGuard`

Constructed in `app.build()` with the MT5 wrapper, magic number, a notifier (or None), and a state-file path
(`runtime/risk_state.json`; `None` = memory only, used by tests).

**Config (new, in `config.py`)**

```
RISK_PERCENT = 1.0; MAX_RISK_PERCENT = 2.0
MAX_OPEN_POSITIONS = 3
MAX_TOTAL_RISK_PERCENT = 3.0
MAX_CURRENCY_RISK_PERCENT = 2.0
DAILY_LOSS_STOP_PERCENT = 3.0
NEWS_BLACKOUT_MINUTES_BEFORE = 15; NEWS_BLACKOUT_MINUTES_AFTER = 15
NEWS_BLACKOUT_IMPACTS = ("high",)
CALENDAR_MAX_AGE_HOURS = 12
EXPOSURE = {canonical: {group: sign}}   # sign of exposure when LONG the instrument
NEWS_CURRENCIES = {canonical: [currency codes]}
```

Exposure map: FX pairs are `{BASE: +1, QUOTE: -1}` (e.g. EURUSD `{"EUR": +1, "USD": -1}`); XAUUSD
`{"XAU": +1, "USD": -1}`; BTCUSD and ETHUSD both `{"CRYPTO": +1, "USD": -1}` (one group, they move together);
USOIL `{"OIL": +1}`; NASDAQ `{"NASDAQ": +1}`. A SHORT flips the signs.

News currencies: FX pairs → both currencies; XAUUSD, BTCUSD, ETHUSD, USOIL, NASDAQ → `["USD"]`. Forex Factory events
with country `"All"` apply to every instrument.

**Open risk of a position** = money lost if the stop is hit from the *current* price:
`abs(order_calc_profit(type, symbol, volume, price_current, sl))` when the stop is on the losing side of the current
price, else 0 (stop already locks in profit). A position **without a stop** counts as unlimited risk → blocks all new
entries (reason shown). Expressed as % of **balance** (same base as sizing).

**Modes.** Guards and the pre-AI filter run in **every** mode (preview, observe, demo, live), so observe mode rehearses
exactly what live would do and its journal data reflects only setups live could actually have taken. Blocked
instruments are not analysed (speed; consistent with live).

**Daily loss stop.** Equity is **whole-account** equity from `account_info()` (includes manual trades; a withdrawal
can look like a loss and trigger the stop: the fail-safe direction). State is keyed by **mode + account login +
server**: `{key: {day: "YYYY-MM-DD", start_equity: float, stopped: bool, stopped_at, reason}}`, so preview, demo and
live, or two accounts, never share a start equity or a stop.
`RiskGuard.update_account(equity, now)` is called from the engine's existing account loop (every 5 s) and at each
cycle start. On the first reading of a new UTC day it records `start_equity` and clears `stopped`. When
`(start_equity - equity) / start_equity * 100 >= DAILY_LOSS_STOP_PERCENT` it sets `stopped`, persists, logs, and
queues one Telegram alert. If the app starts mid-day, the first equity it sees becomes the day's start (documented
limitation). State is written atomically (temp file + replace). A corrupt/unreadable state file → start fresh for the
day and log a warning.

**Calendar.** `RiskGuard.update_calendar(events, fetched_at_ts)` is called by the engine after news collection.
`NewsHub.collect()` changes to also return `calendar_fetched_at` (timestamp of the last successful Forex Factory
fetch) and to return the last good calendar even when the current fetch failed. If the calendar is missing or older
than `CALENDAR_MAX_AGE_HOURS`, the blackout cannot be checked → **all new entries blocked** with the reason
"Economic calendar unavailable; news blackout cannot be checked". `PreviewNews` returns an empty, fresh calendar.

**Checks.**

- `entry_block(canonical, now)` → reason or None. Instrument-level blocks that do not depend on size: daily stop
  hit, calendar unavailable, blackout active for one of its currencies (reason names the event and its UTC time),
  any bot position without a stop, open position count ≥ max, total open risk ≥ max.
- `check_new_entry(canonical, side, new_risk_money, balance, now)` → reason or None. Runs `entry_block`, then checks
  that open risk + new risk ≤ total cap and that, for every exposure group, |net group risk after adding the new
  trade| ≤ currency cap (net: a long EURUSD and a long USDCHF cancel on USD). Risk of the new trade is the actual
  sized risk (`volume × loss per lot`).
- Any exception inside a check → returns a blocking reason ("Risk guard error (…); entry blocked").
- `status(now)` → dict for the dashboard: limits, current values, per-group exposure, daily P&L % vs stop, stopped
  flag, calendar age, active and next-3-hours blackouts.

Positions are read once per check via the executor's existing `bot_positions()` (magic-scoped); the guard never
looks at manual trades except through what MT5 reports as the bot's.

### Engine changes (`engine.py`)

Order of a cycle becomes:

1. Eligibility (unchanged).
2. Collect news (now parallel) → `guard.update_calendar(...)`; `guard.update_account(...)`.
3. **Pre-AI filter**: for each eligible instrument **with no bot position**, `guard.entry_block()`; blocked ones get
   eligibility-style status "Blocked: <reason>", are kept visible, and are excluded from the news/technical/risk
   payloads. Instruments **with** a bot position always continue (the risk manager may CLOSE them).
   If nothing remains, the cycle ends with zero AI calls.
4. News / technical / risk AI stages (unchanged, on the filtered list).
5. Execution: `Executor._open()` calls `guard.check_new_entry()` after sizing and before `order_check`. Blocked →
   status `BLOCKED` with the reason. Closes are never checked. For REVERSE the close leg runs as today; if the guard
   then blocks the open leg, the existing `REVERSE_CLOSED_ONLY` outcome applies (the instrument is left flat, which
   is the lower-risk result) and the detail names the guard reason.
6. Journal: record setups (below), then the cycle finishes.

Journal scoring runs at the start of step 3 using the M15 candles already fetched in step 1 (no extra MT5 calls).

### New module `aibot/journal.py`: `TradeJournal`

SQLite at `runtime/journal.sqlite3` (`":memory:"` in tests), one connection guarded by a lock
(`check_same_thread=False`). Only the scan thread writes; the dashboard reads a cached stats dict refreshed after each
cycle.

Table `signals`: id, cycle_id, created_at (UTC epoch), mode, canonical, broker_symbol, side, entry, sl, tp, rr,
confidence, spread (ask−bid at signal time), decision (OPEN/KEEP/…/NONE or NULL), execution_status, taken (bool:
execution FILLED/PARTIAL/REVERSED), status (OPEN/WIN/LOSS/EXPIRED/GAP), result_r, closed_at.

**Recording**: every technical result with setup LONG or SHORT (i.e. passed validation) in a real (non-Sim) cycle.
REJECTED/WAIT are not recorded. **De-duplication**: a new setup is not recorded while an OPEN (unscored) signal
already exists for the same instrument, side and mode, because repeated near-identical setups would win or lose
together and inflate the stats. An opposite-side setup is recorded.

**Scoring** (`score(canonical, candles_utc, now)`): for each OPEN signal of that instrument, walk closed M15 candles
whose open time (converted to UTC) is ≥ `created_at`, oldest first. Candles are bid prices.
- LONG: loss if `low <= sl`; win if `high >= tp`.
- SHORT (exits at ask): loss if `high + spread >= sl`; win if `low + spread <= tp`.
- Both on the same candle → LOSS (conservative). WIN = +rr R, LOSS = −1 R.
- No hit after `SIGNAL_MAX_HOURS = 48` → EXPIRED, result_r = signed (last close − entry) / |entry − sl|
  (for SHORT using close + spread).
- If the earliest available candle starts more than one bar after `created_at` (history gap, e.g. the bot was off),
  status GAP, excluded from stats.

**Stats** (for the current mode only, so preview data never mixes with demo/live): overall and per instrument:
count scored, wins, losses, expired, win rate, average R (expectancy), total R; plus the same split by taken /
not taken.

### New module `aibot/trailing.py`: `TrailingStop`

Why: lock in profit on winning trades, even small ones, without choking off the 2.4 ATR targets.

- Runs inside the existing 5-second account loop (`Engine._account_loop` → `refresh_account`), after the account
  read. Pure Python, **no AI calls**, scans unaffected. Acts in **demo, live and preview** (MockMT5); in observe it
  computes nothing and sends nothing. Sim never touches it.
- Config: `TRAIL_START_ATR = 0.5`, `TRAIL_DISTANCE_ATR = 1.0`, `TRAIL_MIN_STEP_ATR = 0.1`.
- ATR: Wilder ATR(14) of closed M15 candles per broker symbol, cached and refreshed at most once per new M15 bar
  (one small `copy_rates_from_pos(sym, M15, 1, 30)` per symbol per 15 min). No ATR → no change.
- Per bot position (magic-scoped, `bot_positions()`), using a fresh quote (`MarketData.fresh_quote`; stale → skip):
  - LONG: profit trigger `bid - open >= 0.5*ATR`. Break-even `be = open + spread` (spread = ask − bid now).
    Candidate `new = max(be, bid - 1.0*ATR)`.
  - SHORT: trigger `open - ask >= 0.5*ATR`. `be = open - spread`. Candidate `new = min(be, ask + 1.0*ATR)`.
  - Stateless ratchet: the current SL already encodes the best price so far; no peak is stored.
  - Send only if the candidate **tightens** the stop (LONG: `new > sl`; SHORT: `new < sl`, or there is no SL) by
    at least `TRAIL_MIN_STEP_ATR*ATR` (break-even move always sent), rounded to the symbol's digits.
  - Broker rules: the new SL must be at least `max(trade_stops_level, trade_freeze_level)*point` away from the
    closing price; if too close, clamp to that distance and send only if it still tightens. TP is kept as is.
  - Request: `TRADE_ACTION_SLTP` with `position`, `symbol`, `sl`, `tp`, `magic`. A failed modify is noted on the
    dashboard and retried on the next tick. **A stop is never loosened**, never set on the wrong side of price,
    and non-bot positions are never touched. Any exception → note and skip (the existing stop stays).
- Telegram (demo/live): one message per position when its stop first reaches break-even or better
  (`"🔒 Profit locked\n{label}: {symbol} {direction} stop moved to {sl} (entry {open})."`). Not on every trail step.
- Interaction: a locked stop counts as zero open risk in `RiskGuard` (already specified), freeing room for new
  trades. AI KEEP decisions never reset the stop. A modify racing a CLOSE fails harmlessly (position gone).
- Dashboard: the risk panel shows how many positions have a locked stop; `state()["trailing"]` lists
  `{symbol, direction, sl, locked}` per bot position.
- MockMT5 gains `TRADE_ACTION_SLTP` support and a way for tests to move a symbol's price.

### Journal: trailing-aware scoring

- Each scored setup also gets `trail_outcome` and `trail_r`, replaying the same rule on closed M15 candles:
  per candle, first check the stop as it stood at the candle's open (LOSS/WIN by sign of locked R, same-candle
  conflicts resolve against us as for the fixed score), then update the stop from that candle's high (LONG) or
  low (SHORT). TP still ends the trade. Expiry at 48 h scores partial R at the last close.
- Stats rows gain `trail_avg_r` and `trail_total_r`; the scorecard shows them beside the fixed-stop numbers.
- This is a candle-level approximation of a 5-second live rule; it is labelled as such on the dashboard.

### Speed

- `NewsHub.collect()` fetches all providers (and both FRED series) concurrently with a `ThreadPoolExecutor`; cache and
  per-provider failure behaviour unchanged.
- Pre-AI filter shrinks AI payloads; no new AI calls anywhere.
- Guard and journal are local computations; the only new MT5 calls are `order_calc_profit` per open bot position.

### Dashboard

`/api/state` gains `risk` (guard status) and `journal` (stats). Two new panels in the Real view:
- **Risk limits**: positions n/3, open risk %/3 %, currency exposure bars (|net| vs 2 %), today's P&L vs −3 % stop
  (red banner when stopped), calendar status, active/upcoming blackouts.
- **Signal scorecard**: overall row + per-instrument table (signals, win rate, avg R, total R), and taken vs not
  taken. Text says scores are simulated from candles, not broker fills.
Sim view hides both panels. All values rendered with `textContent` (existing rule).

### Tests (pytest, mock MT5)

Guard: each cap blocks at the boundary and allows just under; net currency exposure (cancelling and stacking cases);
position without SL blocks; daily stop triggers, persists across a new `RiskGuard` instance, resets next UTC day;
blackout before/after window and `"All"` events; stale/missing calendar blocks; exception fails closed; closes and
REVERSE's close leg never blocked; pre-AI filter drops blocked instruments and reduces payload; zero AI calls when all
are blocked. Journal: LONG/SHORT win, loss, same-candle → loss, spread applied to SHORT, expiry, gap, stats by mode and
taken/not taken, Sim never writes. News: providers fetched concurrently (timing test with slow fake fetch).
Existing suite updated for the new risk defaults; Node-dependent test skips when `node` is missing.

## Calls made by the designer (not decided by the user)

- Exact exposure groups (BTC+ETH as one CRYPTO group; NASDAQ and OIL not counted as USD exposure).
- Open risk measured from current price, as % of balance; position without SL blocks all entries.
- Fail closed when the calendar is unavailable/older than 12 h.
- Mid-day start uses first-seen equity as the day's start.
- Journal: SQLite; same-candle → LOSS; 48 h expiry; GAP excluded; stats per current mode.
- Daily stop blocks entries only; it does not close positions.
- Guards run in all modes; blocked instruments are not analysed or journaled.
- Daily stop uses whole-account equity; state keyed by mode + login + server.
- Journal de-duplicates: one OPEN signal per instrument + side + mode.
- REVERSE whose open leg is blocked ends flat (`REVERSE_CLOSED_ONLY`).

- Trailing (2026-12-22): break-even = entry ± spread; trailing runs in the 5 s account loop with ATR cached per M15
  bar; minimum step 0.1 ATR to avoid order spam; one Telegram message per position at break-even; also active in
  preview so it can be seen on the mock.

## Left to the builder

File/function layout inside the new modules, dashboard styling (match existing tokens), SQL schema details beyond the
fields above, test structure.
