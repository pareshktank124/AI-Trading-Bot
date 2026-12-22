# Risk Guards and Trade Journal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enforce portfolio-level loss limits (position/risk/currency caps, daily loss stop, news blackout) in deterministic Python, lock in profit with a break-even + trailing stop, and journal + score every valid AI setup (fixed and trailing) so profitability can be measured.

**Architecture:** A new `RiskGuard` (`aibot/risk_guard.py`) is consulted by the engine before the AI stages (drops instruments that cannot open a trade) and by the executor right before an order is sent. A new `TradeJournal` (`aibot/journal.py`, SQLite) records valid setups after each cycle and scores open ones from the M15 candles the eligibility step already fetched. News providers are fetched concurrently. A new `TrailingStop` (`aibot/trailing.py`) runs in the 5-second account loop and only ever tightens bot stops.

**Tech Stack:** Python 3.8+ stdlib (`sqlite3`, `concurrent.futures`, `json`), existing numpy/certifi, pytest with `MockMT5`.

**Spec:** `docs/superpowers/specs/2026-12-21-risk-guards-and-trade-journal-design.md`

## Global Constraints

- Python 3.8+; no new third-party dependencies.
- All MT5 access through the injected mt5 object (`LockedMT5` in the app, `MockMT5` in tests).
- Guards block **new entries only**; never a close or the close leg of REVERSE.
- Trailing: a stop is **never loosened**, never placed on the wrong side of price, and non-bot positions are never modified.
- Every guard error or missing input **blocks** the entry (fail closed) with a human-readable reason.
- No extra AI calls; scans must not get slower.
- Simulation (`aibot/simulation.py`) must never touch the guard or the journal.
- No secrets in any new file, state file, or API response.
- Dashboard renders server values with `textContent` only (no `innerHTML`).
- Test command: `python -m pytest tests -q -p no:cacheprovider` (venv with numpy, certifi, pytest).

## Review Focus

1. A bot-magic position on a symbol not in `config.BROKER_SYMBOLS` → counted in position count and total risk under its own group, no crash. (Task 3 test `test_unknown_symbol_position_counted`)
2. `order_calc_profit` returning `None` for an open position → new entries blocked with a reason, no exception. (Task 3 test `test_calc_profit_none_fails_closed`)
3. Forex Factory event times with non-UTC offsets → blackout window computed in UTC. (Task 3 test `test_blackout_offset_timezone`)
4. Corrupt or half-written `risk_state.json` → fresh state for today plus a logged warning, no crash. (Task 4 test `test_corrupt_state_file_starts_fresh`)
5. Zero or missing equity (account unavailable, start equity 0) → entries blocked, no ZeroDivisionError. (Task 4 test `test_account_unavailable_or_zero_equity_blocks`)

---

### Task 1: Config defaults and housekeeping

**Files:**
- Modify: `aibot/config.py`
- Modify: `aibot/news.py:132` (remove dead `if True else []`)
- Modify: `tests/test_misc.py` (Node test skip; RISK_PERCENT assertion; `/api/settings` risk 2.5 → 1.5)
- Modify: `tests/test_pipeline.py:148-155`, `tests/test_execution.py:15-24` (use `config.RISK_PERCENT` instead of literal 5 %)

**Interfaces:**
- Produces (in `config`): `RISK_PERCENT = 1.0`, `MAX_RISK_PERCENT = 2.0`, `MAX_OPEN_POSITIONS = 3`, `MAX_TOTAL_RISK_PERCENT = 3.0`, `MAX_CURRENCY_RISK_PERCENT = 2.0`, `DAILY_LOSS_STOP_PERCENT = 3.0`, `NEWS_BLACKOUT_MINUTES_BEFORE = 15`, `NEWS_BLACKOUT_MINUTES_AFTER = 15`, `NEWS_BLACKOUT_IMPACTS = ("high",)`, `CALENDAR_MAX_AGE_HOURS = 12`, `SIGNAL_MAX_HOURS = 48`, `EXPOSURE: dict[str, dict[str, int]]`, `NEWS_CURRENCIES: dict[str, list[str]]`.
- `EXPOSURE`: 7 FX pairs `{BASE: 1, QUOTE: -1}`; `XAUUSD {"XAU": 1, "USD": -1}`; `BTCUSD`, `ETHUSD` `{"CRYPTO": 1, "USD": -1}`; `USOIL {"OIL": 1}`; `NASDAQ {"NASDAQ": 1}`.
- `NEWS_CURRENCIES`: FX pairs → `[BASE, QUOTE]`; XAUUSD, BTCUSD, ETHUSD, USOIL, NASDAQ → `["USD"]`.

- [ ] **Step 1: Update tests first**
  - `test_settings_and_env_files`: `config.RISK_PERCENT == 1.0 and config.MAX_RISK_PERCENT == 2.0`; add `set(config.EXPOSURE) == set(config.INSTRUMENTS) == set(config.NEWS_CURRENCIES)`.
  - `test_brief_navigation_wraps_through_all_instruments`: `if shutil.which("node") is None: pytest.skip("node not installed")`.
  - `test_control_payload_validation`: good payload `risk_percent` 1.5; add `{"risk_percent": 2.5}` to the bad list.
  - `test_risk_setting_captured_for_whole_cycle`: mid-cycle `set_controls(risk=0.5)`; asserts compare to `config.RISK_PERCENT`.
  - `test_sizing_rounds_down_and_uses_actual_risk`: replace `0.05` with `config.RISK_PERCENT / 100`.
- [ ] **Step 2: Run, expect failures** on the RISK/MAX values and the bad-payload case.
- [ ] **Step 3: Edit `config.py`** with the values above; remove dead code in `news.py`.
- [ ] **Step 4: Run full suite; expect all pass** (Node test skipped).
- [ ] **Step 5: Commit** `feat: lower default risk, add risk-guard config`.

### Task 2: Parallel news fetch and last-good calendar

**Files:**
- Modify: `aibot/news.py` (`NewsHub._provider`, `NewsHub.collect`)
- Modify: `aibot/engine.py` (`PreviewNews.collect`)
- Test: `tests/test_misc.py`

**Interfaces:**
- Produces: `NewsHub.collect(now=None) -> dict` with the existing keys plus `"calendar_fetched_at": float | None` (epoch of the last **successful** Forex Factory fetch). `"calendar"` is the last good calendar whenever one exists, even if this fetch failed. `PreviewNews.collect()` returns `calendar: []`, `calendar_fetched_at: time.time()`.
- Providers (forexfactory, fred, gdelt, fed, ecb, eia) run concurrently in a `ThreadPoolExecutor`; the two FRED series fetch concurrently too. Cache writes are guarded by a lock. Each cache record gains `ok_ts` (time of the last success).

- [ ] **Step 1: Write failing tests**
```python
def test_news_providers_fetched_concurrently():
    def slow(url): time.sleep(0.3); raise OSError("down")
    t0 = time.time(); news.NewsHub(fetch=slow).collect(); assert time.time() - t0 < 1.0   # 7 URLs sequentially = 2.1 s

def test_calendar_last_good_kept_on_failure():
    # 1st collect: FF returns one high-impact USD event 1 h ahead; 2nd collect (ttl=0): FF raises
    # assert 2nd["calendar"] == 1st["calendar"] and 2nd["calendar_fetched_at"] == 1st["calendar_fetched_at"]
    # and the forexfactory source shows ok=False in 2nd["sources"]
```
- [ ] **Step 2: Run; expect FAIL** (timing about 2.1 s; KeyError `calendar_fetched_at`).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run the full suite; expect PASS** (`test_news_cache_independent_failures_and_untrusted_text` still passes).
- [ ] **Step 5: Commit** `perf: fetch news providers concurrently; keep last good calendar`.

### Task 3: RiskGuard: exposure, caps, blackout

**Files:**
- Create: `aibot/risk_guard.py`
- Modify: `aibot/mt5_exec.py` (`Executor.bot_positions` adds `"price_current"`: `getattr(p, "price_current", p.price_open)`)
- Test: `tests/test_risk_guard.py`

**Interfaces:**
- `class RiskGuard(mt5, magic: int, mode: str, notifier=None, state_path=None, now_fn=time.time)`
- `update_calendar(events: list[dict], fetched_at: float | None) -> None`. Events use the `news.parse_forex_factory` shape (`scheduled_at` ISO string, `currency`, `title`, `impact`).
- `open_risk() -> dict`: `{"positions": int, "balance": float, "total_pct": float, "groups": {group: signed_pct}, "unprotected": [ticket], "by_ticket": {ticket: pct}}`. Reads `mt5.positions_get()` filtered by magic, plus `mt5.account_info().balance`.
- `entry_block(canonical: str, now: float | None = None) -> str | None`
- `check_new_entry(canonical: str, side: str, new_risk_money: float, now: float | None = None) -> str | None`. `side` is `"BUY"` or `"SELL"`.
- `status(now: float | None = None) -> dict` (used by Task 5): `{"limits": {...config values}, "positions": int, "total_pct": float, "groups": {...}, "daily": {...} (Task 4), "calendar_age_minutes": float | None, "blackouts": [{"currency", "title", "at", "active": bool}]}`, covering events whose window is active or starts within 3 h.
- Module function `symbol_canonical(broker_symbol: str) -> str`: reverse lookup over `config.BROKER_SYMBOLS`; an unknown symbol returns itself.

Rules (from spec):
- Position risk is `max(0, -order_calc_profit(ORDER_TYPE_BUY/SELL, sym, volume, price_current, sl))`, as a % of balance. `sl == 0` marks the position unprotected. `None` from `order_calc_profit` raises.
- Group exposure: `pct * EXPOSURE[canon][group] * (+1 BUY, -1 SELL)`, summed per group. An unknown canonical uses `{canon: 1}`.
- `entry_block` order:
  1. daily stop (Task 4; return None from the stub here)
  2. calendar missing or older than `CALENDAR_MAX_AGE_HOURS` → `"Economic calendar unavailable; news blackout cannot be checked."`
  3. blackout for any currency in `NEWS_CURRENCIES[canon]` or `"ALL"` (case-insensitive), impact in `NEWS_BLACKOUT_IMPACTS`, now within [event − 15 min, event + 15 min] → `f"News blackout: {currency} {title} at {HH:MM} UTC."`
  4. an unprotected bot position → reason naming the ticket
  5. positions ≥ `MAX_OPEN_POSITIONS`
  6. `total_pct >= MAX_TOTAL_RISK_PERCENT`
- `check_new_entry`: runs `entry_block`. Then blocks if `total_pct + new_pct > MAX_TOTAL_RISK_PERCENT`. Then blocks if any group's `abs(after) > MAX_CURRENCY_RISK_PERCENT and abs(after) > abs(before)` (trades that reduce exposure are allowed).
- Both public checks wrap their body in try/except: on an exception, return `f"Risk guard error ({type(e).__name__}); entry blocked."`.

- [ ] **Step 1: Write failing tests** with a `MockMT5` plus `mt5.positions.append(NS(...))` helpers (magic = bot magic; `price_current`, `sl`, `type`, `volume`, `symbol`, `ticket`). Balance 10 000; a fresh calendar via `update_calendar([], now)`.
  - `test_max_positions_blocks_at_limit`: 2 positions → None; 3 → reason contains "3".
  - `test_total_risk_cap`: open risk 2.0 %, new 1.0 % → None; new 1.01 % → blocked.
  - `test_currency_stacking_blocked_and_netting_allowed`: long EURUSDm 1 % + long GBPUSDm 1 % (USD −2 %) → new long AUDUSD blocked ("USD" in reason); new long USDCHF allowed (USD reduced).
  - `test_crypto_one_group`: long BTCUSDm 1.5 % → long ETHUSD 1 % blocked ("CRYPTO").
  - `test_unprotected_position_blocks_everything`: a position with `sl=0` → any canonical blocked.
  - `test_locked_profit_stop_counts_zero`: long with sl above price_current → total_pct == 0.
  - `test_unknown_symbol_position_counted`: position on `"FOOBAR"` → `open_risk()["positions"] == 1` and `"FOOBAR" in groups`.
  - `test_calc_profit_none_fails_closed`: monkeypatch `order_calc_profit` → None, with one position → `entry_block` returns a reason starting with "Risk guard error".
  - `test_blackout_window_edges`: high USD event at T. At T−16 min → None for EURUSD; at T−15 min → blocked; at T+15 min → blocked; at T+16 min → None. A "medium" event never blocks. An "All" event blocks NASDAQ. A JPY event doesn't block EURUSD.
  - `test_blackout_offset_timezone`: event `scheduled_at="2026-12-01T05:10-05:00"`, now = 10:00 UTC → blocked.
  - `test_stale_or_missing_calendar_blocks`: `update_calendar([], None)` → blocked; fetched 12 h + 1 s ago → blocked; 11 h ago → None.
- [ ] **Step 2: Run `pytest tests/test_risk_guard.py`; expect FAIL** (module missing).
- [ ] **Step 3: Implement `aibot/risk_guard.py`** per Interfaces and Rules; add `price_current` to `bot_positions`.
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: risk guard with position, total, currency caps and news blackout`.

### Task 4: RiskGuard: daily loss stop with persistence

**Files:**
- Modify: `aibot/risk_guard.py`
- Test: `tests/test_risk_guard.py`

**Interfaces:**
- `update_account(now: float | None = None) -> None`. Reads `mt5.account_info()`. State key `f"{mode}:{login}@{server}"`. A new UTC date (from `now`) → `{"day", "start_equity": equity, "stopped": False}`, persisted. Loss % = `(start − equity) / start * 100`. When it's ≥ `DAILY_LOSS_STOP_PERCENT` and not yet stopped → `stopped=True`, `stopped_at`, `reason` set, persisted, logged, and `notifier.send(text)` sent once if a notifier exists. `account_info()` returning None, or equity or start ≤ 0 → internal flag `account_ok=False`.
- `entry_block` step 1 calls `update_account(now)` first. Blocks with `"Daily loss stop: equity is X.XX% below today's start; no new trades until 00:00 UTC."` or `"MT5 account data unavailable; entry blocked."`
- `status()["daily"] = {"day", "start_equity", "equity", "pnl_pct", "stop_pct", "stopped": bool}`.
- Persistence: JSON `{key: {...}}` at `state_path`, written atomically (`tmp` then `os.replace`), only when the state changes. `state_path=None` → in memory only. An unreadable or invalid file → `{}` plus `log.warning`.
- Alert text (exact): `"⛔ DAILY LOSS STOP\n{label}: equity {equity:.2f} is {pct:.2f}% below today's start {start:.2f}.\nNo new trades until 00:00 UTC. Open positions keep their stops."`, where label is `"LIVE"` or `"DEMO"` from mode.

- [ ] **Step 1: Write failing tests** (MockMT5 `balance` is the equity with no positions, so set `mt5.balance` to move equity):
  - `test_daily_stop_triggers_at_threshold`: start 10 000; equity 9 701 → None; equity 9 700 → blocked ("Daily loss stop"); notifier got exactly one message, even after repeated calls.
  - `test_daily_stop_persists_across_restart(tmp_path)`: trigger, then build a new `RiskGuard` with the same path → still blocked.
  - `test_daily_stop_resets_next_utc_day`: trigger; advance the clock past 00:00 UTC → None, and start_equity is the new equity.
  - `test_state_keyed_by_mode_and_account(tmp_path)`: stop in mode "demo"; a guard in mode "live" on the same file → not blocked; a different login → not blocked.
  - `test_corrupt_state_file_starts_fresh(tmp_path)`: write `"{not json"` → the guard builds, `entry_block` → None, a warning is logged (caplog).
  - `test_account_unavailable_or_zero_equity_blocks`: `account_info` → None → blocked; balance 0 → blocked; no exception.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: daily loss stop persisted per mode and account`.

### Task 5: Wire RiskGuard into executor, engine and app

**Files:**
- Modify: `aibot/mt5_exec.py` (`Executor.__init__(..., guard=None)`, `_open`)
- Modify: `aibot/engine.py` (`Engine.__init__(..., guard=None, journal=None)`, `_cycle`, `refresh_account`, `state`, `status_text`)
- Modify: `aibot/app.py` (`build`)
- Modify: `tests/conftest.py` (`make()` builds a `RiskGuard(mt5, s.magic, mode, notifier if demo/live else None, None, now_fn=clock)` and passes it to Executor and Engine. `FakeNews(fail=False, calendar=None)` returns `calendar or []` and `calendar_fetched_at=clock()`, so `make()` passes the clock to FakeNews.)
- Test: `tests/test_pipeline.py`, `tests/test_execution.py`

**Interfaces:**
- Consumes: Task 3/4 `RiskGuard` API.
- `Executor._open`: after `size_volume` succeeds and before `_precheck`: `why = self.guard.check_new_entry(canonical, "BUY"/"SELL", vol * loss, self.now())`. When blocked → `{"status": "BLOCKED", "detail": why}`. `_close` is untouched.
- `Engine._cycle`, after the news bundle (and after the `all_failed` early return): `guard.update_calendar(bundle["calendar"], bundle.get("calendar_fetched_at"))`. Then for each eligible name whose `exe.bot_positions(sym)` is empty and `guard.entry_block(n, now)` is truthy: set `by[n]["blocked"] = why` and remove it from `names`. If `names` becomes empty → stage news `"skipped"` with summary `"All eligible instruments blocked by risk limits; no AI calls made."`, mark the other stages skipped, and `_finish(..., "All eligible instruments blocked by risk limits; zero AI calls.")`.
- `status_text(i)`: when `i.get("blocked")`, return `"Blocked: " + i["blocked"]`, checked right after eligibility.
- `refresh_account` also calls `guard.update_account()` and caches `self.risk_status = guard.status()` (both inside the existing try). `state()` adds `"risk": self.risk_status` (None without a guard).
- `app.build`: one `RiskGuard(mt5, s.magic, s.mode, notifier if s.mode in ("demo","live") else None, settings_mod.RUNTIME / "risk_state.json")`, shared by Executor and Engine.

- [ ] **Step 1: Write failing tests**
  - `test_blackout_drops_instrument_before_ai` (pipeline): FakeNews calendar has a high USD event in 5 min. With every instrument eligible on a weekday, all instruments map to USD news, so every one is blocked → `ai.total == 0`; `status_text` starts with "Blocked: News blackout"; no `order_send`.
  - `test_blocked_instrument_excluded_from_payload`: event with currency "JPY" → USDJPY absent from `ai.payloads["news"]["instruments"]`, EURUSD present.
  - `test_existing_position_still_reviewed_when_blocked` (execution): open a bot EURUSD long via a first cycle. Then a blackout on USD, technical SHORT, risk REVERSE → close leg runs, final status `REVERSE_CLOSED_ONLY`, detail contains "News blackout", and the position count afterwards is 0.
  - `test_currency_cap_blocks_third_usd_trade_at_execution`: technical LONG for EURUSD, GBPUSD, AUDUSD, all OPEN → two FILLED, AUDUSD `BLOCKED`, detail contains "USD".
  - `test_close_never_blocked_by_daily_stop`: open EURUSD; drop `mt5.balance` 5 %; risk CLOSE → `CLOSED`.
  - `test_state_exposes_risk`: after `eng.refresh_account()`, `eng.state()["risk"]["limits"]["max_open_positions"] == 3`.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run the full suite; expect PASS.** Fix existing tests only where the new limits legitimately change the outcome (note each one in the commit message).
- [ ] **Step 5: Commit** `feat: enforce risk guard before AI calls and before every entry`.

### Task 6: TradeJournal module

**Files:**
- Create: `aibot/journal.py`
- Test: `tests/test_journal.py`

**Interfaces:**
- `class TradeJournal(path=":memory:", max_hours=config.SIGNAL_MAX_HOURS)`: a single sqlite3 connection (`check_same_thread=False`) plus a `threading.Lock`; the table is created if missing.
- `record(cycle_id: int, mode: str, canonical: str, broker_symbol: str, tech: dict, bid: float, ask: float, atr: float, decision: dict | None, execution: dict | None, now: float) -> bool`. `tech` is a validated LONG/SHORT dict (`setup, entry, sl, tp, rr, confidence`). Returns False and inserts nothing when an OPEN row exists for the same (mode, canonical, side). `taken = execution status in ("FILLED", "PARTIAL", "REVERSED")`. `spread = ask − bid`.
- `score(canonical: str, mode: str, candles: list[dict], now: float) -> int`. Candles are closed M15 candles in UTC: `time` (open epoch), `high`, `low`, `close`, oldest first. Returns the number of signals closed by this call.
- `stats(mode: str) -> dict`: `{"overall": Row, "taken": Row, "not_taken": Row, "by_instrument": {canonical: Row}, "open": int}`, where `Row = {"signals": int, "wins": int, "losses": int, "expired": int, "win_rate": float | None, "avg_r": float | None, "total_r": float, "trail_avg_r": float | None, "trail_total_r": float}`. Only WIN, LOSS and EXPIRED count; GAP and OPEN are excluded (OPEN goes in `"open"`).

Scoring algorithm for one OPEN signal (created_at `c`, horizon `h = c + max_hours*3600`):
```
if candles and candles[0]["time"] > c: status GAP                     # history doesn't reach back to the signal
window = [k for k in candles if c <= k["time"] < h]
for k in window (oldest first):
    LONG:  loss = k.low <= sl;             win = k.high >= tp
    SHORT: loss = k.high + spread >= sl;   win = k.low + spread <= tp
    if loss: LOSS, r = -1      (checked first: same candle → LOSS)
    elif win: WIN, r = +rr
if no hit and now >= h: EXPIRED, r = (exit − entry)/(entry − sl) for LONG with exit = last window close,
                        (entry − exit)/(sl − entry) for SHORT with exit = last close + spread; r = 0.0 if window empty
```

Trailing replay (same signal, same window, stored as `trail_outcome`, `trail_r`; uses `config.TRAIL_START_ATR`, `config.TRAIL_DISTANCE_ATR`; no min step, no broker distance):
```
stop = sl; risk = |entry − sl|
for k in window (oldest first):
    LONG:  if k.low <= stop: r = (stop − entry)/risk; outcome WIN if r > 0 else LOSS; stop
           elif k.high >= tp: WIN, r = rr; stop
           if k.high − entry >= START*atr: stop = max(stop, entry + spread, k.high − DIST*atr)
    SHORT: if k.high + spread >= stop: r = (entry − stop)/risk; WIN if r > 0 else LOSS; stop
           elif k.low + spread <= tp: WIN, r = rr; stop
           if entry − (k.low + spread) >= START*atr: stop = min(stop, entry − spread, k.low + spread + DIST*atr)
no hit and now >= h: EXPIRED with the fixed formula above
```
A signal closes only when **both** scores are final (fixed and trailing can end on different candles).

- [ ] **Step 1: Write failing tests**
  - `test_long_win`, `test_long_loss`, `test_short_win_uses_spread` (low + spread must reach tp: one candle with low exactly at tp → not a win when spread > 0), `test_same_candle_counts_loss`.
  - `test_expired_after_48h_with_partial_r`: no hit; now = c + 48 h; last close halfway to tp → EXPIRED, r ≈ 0.5 × rr (allow 1e-9).
  - `test_gap_excluded`: candles start after c → GAP; `stats` overall signals == 0.
  - `test_dedupe_same_side_open`: second record with the same side → False; opposite side → True; after the first is scored, same side → True.
  - `test_stats_by_mode_and_taken`: two demo signals (one taken WIN at 2R, one not taken LOSS) plus one preview WIN → `stats("demo")["overall"] == {signals 2, wins 1, losses 1, expired 0, win_rate 0.5, avg_r 0.5, total_r 1.0}`; taken.total_r 2.0; not_taken.total_r −1.0.
  - `test_file_journal_persists(tmp_path)`: record, reopen at the same path → still OPEN (stats open == 1).
  - `test_trailing_replay_locks_profit`: LONG entry 1.1000, sl 1.0985, tp 1.1036, atr 0.0010, spread 0.0001. Candle 1 high 1.1020 (no hit; stop → max(1.1001, 1.1010) = 1.1010). Candle 2 low 1.1005 → fixed still OPEN; trailing WIN with trail_r ≈ (1.1010 − 1.1000)/0.0015.
  - `test_trailing_replay_same_as_fixed_when_never_in_profit`: price falls straight to sl → both LOSS, r = −1.
  - `test_trailing_short_breakeven_uses_spread`: SHORT; a candle whose low + spread is 0.5 ATR below entry → stop ≤ entry − spread; next candle high + spread hits it → trail_r > 0.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: trade journal that scores every AI setup, fixed and trailing`.

### Task 7: Wire journal into engine and app

**Files:**
- Modify: `aibot/engine.py`, `aibot/app.py`, `tests/conftest.py` (`make()` passes `TradeJournal()`)
- Test: `tests/test_pipeline.py`, `tests/test_misc.py`

**Interfaces:**
- Consumes: Task 6 API.
- In `_cycle`, right after the eligibility loop: for each eligible snap, `journal.score(n, mode, [dict(c, time=c["time"] - off) for c in snap["m15"]], now)`.
- Before the final `_finish` of a cycle that reached the technical stage: for each analysed name whose `tech[n]["setup"]` is LONG or SHORT, call `journal.record(cid, mode, n, sym, tech[n], bid, ask, atrs[n], by[n].get("decision"), by[n].get("execution"), now)`.
- In `_finish`: `self.journal_stats = journal.stats(mode)`. `state()` adds `"journal": self.journal_stats` (None without a journal).
- Every journal call is wrapped: an exception → `self.note(f"Journal error: {type(e).__name__}", "warn")`; the cycle continues.
- `app.build`: `TradeJournal(settings_mod.RUNTIME / "journal.sqlite3")`.

- [ ] **Step 1: Write failing tests**
  - `test_cycle_records_valid_setups_only`: tech LONG EURUSD plus WAIT for the rest → `journal.stats("demo")["open"] == 1`.
  - `test_observe_mode_records_not_taken`: observe mode, LONG EURUSD → after a forced score that hits tp, `stats("observe")["not_taken"]["wins"] == 1`.
  - `test_journal_error_does_not_break_cycle`: monkeypatch `record` to raise → the cycle finishes, the execution result is present, and the log has "Journal error".
  - `test_sim_never_touches_journal` (misc): run `Simulation().run(delay=0)` → engine journal `stats` unchanged; assert `"journal"` and `"risk_guard"` not in `aibot.simulation.__dict__`.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit** `feat: record and score setups every cycle`.

### Task 8: Break-even and trailing stop

**Files:**
- Modify: `aibot/config.py` (`TRAIL_START_ATR = 0.5`, `TRAIL_DISTANCE_ATR = 1.0`, `TRAIL_MIN_STEP_ATR = 0.1`, `TRAIL_ATR_BARS = 100`)
- Create: `aibot/trailing.py`
- Modify: `aibot/mock_mt5.py` (`TRADE_ACTION_SLTP = 6`; `order_send` with that action updates `sl`/`tp` of the matching position and returns retcode 10009, scripted results apply the same way without opening/closing anything; `self.mid = {}` broker symbol → mid price override used by `symbol_info_tick`)
- Modify: `aibot/engine.py` (`Engine.__init__(..., trailing=None)`; `refresh_account` calls `trailing.tick()` after the account read, inside its own try; `state()["trailing"]`), `aibot/app.py`, `tests/conftest.py`
- Test: `tests/test_trailing.py`

**Interfaces:**
- Module function `trail_target(direction: str, open_price: float, sl: float, bid: float, ask: float, atr: float) -> float | None` (`direction` "BUY"/"SELL"): the spec rule, no min step, no broker distance. LONG: None unless `bid − open >= START*atr`, else `max(open + (ask − bid), bid − DIST*atr)`. SHORT mirrored with `ask`, `open − spread`, `ask + DIST*atr`. Returns None when the result does not tighten `sl` (`sl == 0` counts as "any value tightens").
- `class TrailingStop(mt5, data, executor, mode, notifier=None, now_fn=time.time)`
  - `tick(now: float | None = None) -> list[dict]`: does nothing in mode `observe`. For each `executor.bot_positions()`: fresh quote via `data.fresh_quote(sym, now)` (stale → skip); ATR via `_atr(sym, now)` (Wilder ATR(14) over `copy_rates_from_pos(sym, M15, 1, TRAIL_ATR_BARS)`, cached per symbol per `int(now // 900)`; None → skip); `trail_target`; clamp to `max(trade_stops_level, trade_freeze_level) * point` from the closing price (bid for BUY, ask for SELL) and drop if it no longer tightens; drop if improvement `< TRAIL_MIN_STEP_ATR * atr` unless this is the first move to break-even or better; round to `digits`; send `{"action": TRADE_ACTION_SLTP, "position": ticket, "symbol": sym, "sl": new, "tp": tp, "magic": magic}` via `mt5.order_send`. Returns one dict per attempted move: `{"ticket", "symbol", "old_sl", "new_sl", "ok": bool, "detail": str}`. Any per-position exception → `ok False`, detail `f"Trailing error ({type(e).__name__})"`, other positions continue.
  - "Locked" = BUY `sl >= open`, SELL `0 < sl <= open`. Telegram (only when a notifier is given, i.e. demo/live) once per ticket the first time a successful move makes it locked; text exactly `f"🔒 Profit locked\n{label}: {symbol} {direction} stop moved to {sl} (entry {open})."` with label LIVE/DEMO. Positions already locked when first seen are marked alerted without a message.
  - `status() -> list[dict]`: `{"ticket", "symbol", "direction", "sl", "locked": bool}` from the last tick.
- Engine: failed moves are noted with level `"warn"` (`f"Trailing stop not moved on {symbol}: {detail}"`), at most once per ticket per minute.
- `app.build`: `TrailingStop(mt5, data, ex, s.mode, notifier if s.mode in ("demo","live") else None)` passed to Engine.

- [ ] **Step 1: Write failing tests** (`tests/test_trailing.py`, MockMT5, a bot BUY EURUSDm at 1.1000 with sl 1.0985 tp 1.1036; force ATR by monkeypatching `TrailingStop._atr` to return 0.0010; set `mt5.mid`):
  - `test_no_move_below_trigger`: bid 1.1004 → no `order_send`.
  - `test_breakeven_at_half_atr`: bid 1.1005 → sl == round(1.1000 + spread, 5); notifier got exactly one "Profit locked" message.
  - `test_trails_one_atr_and_never_loosens`: bid 1.1030 → sl ≈ 1.1020; then bid 1.1015 → no `order_send`, sl stays 1.1020.
  - `test_min_step_suppresses_tiny_moves`: after sl 1.1020, bid 1.10305 → no send; bid 1.1032 → send.
  - `test_short_mirror`: bot SELL at 1.1000, sl 1.1015; ask 1.0995 → sl == 1.1000 − spread; ask 1.0970 → sl ≈ 1.0980.
  - `test_broker_distance_clamp`: `trade_stops_level` 300 points → new sl at least 0.0030 below bid, and only sent if it still tightens.
  - `test_foreign_position_untouched`: `add_foreign_position("EURUSDm")` in deep profit → never modified.
  - `test_stale_quote_skips`: symbol in `mt5.stale` → no send, no exception.
  - `test_failed_modify_retried_next_tick`: `send_script=[NS(retcode=10006, comment="reject")]` → first tick `ok False`, sl unchanged; second tick moves it.
  - `test_observe_mode_does_nothing`: mode "observe" → `tick()` returns [] and no `order_send`.
  - `test_already_locked_on_start_no_alert`: position with sl above open at first sight → no Telegram message.
  - `test_engine_refresh_runs_trailing` (pipeline): `make()` with trailing; `eng.refresh_account()` moves the stop and `eng.state()["trailing"][0]["locked"]` is True.
- [ ] **Step 2: Run `pytest tests/test_trailing.py`; expect FAIL** (module missing).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run the full suite; expect PASS** (`test_locked_profit_stop_counts_zero` from Task 3 still passes).
- [ ] **Step 5: Commit** `feat: break-even and trailing stop in the account loop`.

### Task 9: Dashboard panels and README

**Files:**
- Modify: `aibot/static/index.html`, `aibot/static/app.js`, `aibot/static/style.css`, `README.md`
- Test: `tests/test_misc.py`

**Interfaces:**
- Consumes: `state.risk` (Task 3/4 `status()` shape) and `state.journal` (Task 6 `stats()` shape).
- HTML: two sections with class `real-only`. `id="risk"` (heading "Risk limits") and `id="score"` (heading "Signal scorecard"), the latter with the note "Scores are simulated from candles, not broker fills." CSS: `body[data-view="sim"] .real-only{display:none}`.
- JS: `renderRisk(st)` shows:
  - positions n/max
  - open risk %/max
  - one bar per exposure group (|net| vs cap; over 80 % of the cap gets the `bad` class)
  - today's P&L % vs −stop %
  - calendar age
  - the blackout list (active ones flagged)
  - trailing: "Stops locked: k of n positions" from `state.trailing`

  It also pushes a `['bad', 'Daily loss stop hit: …']` banner message when `risk.daily.stopped`. `renderScore(st)` shows the overall, taken and not-taken rows plus a per-instrument table (signals, win rate, avg R, total R, trailing avg R, trailing total R), with "–" for nulls; note text adds "Trailing results replay the rule on 15-minute candles." Both are called from `render()` in the Real view only; use `h()`/`textContent` only.
- README: replace the 5 % risk text, add a "Risk limits" section (each config value and what it does, fail-closed behaviour, the daily stop being per mode and account), a "Trade journal" section (scoring rules, `runtime/journal.sqlite3`), a "Trailing stop" section (0.5 ATR break-even, 1 ATR trail, only while the bot runs, never loosens), and the parallel news fetch.

- [ ] **Step 1: Write failing tests**
  - `test_dashboard_has_risk_and_score_panels`: html contains `id="risk"`, `id="score"`, `real-only`; js contains `renderRisk` and `renderScore`; `innerHTML` still absent.
  - `test_api_state_has_risk_and_journal(srv)`: GET `/api/state` → JSON has the keys `risk` and `journal`.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement**, matching the existing design tokens (`#bdff3c` accent, `.panel`, `.mono`, `.bad`, `.pos`, `.neg`).
- [ ] **Step 4: Run the full suite; expect PASS.** Then smoke-test preview mode: `BOT_MODE=preview python -m aibot.app` with `BOT_PORT=8799`; `curl -s -H 'Host: 127.0.0.1:8799' localhost:8799/api/state` shows `risk` populated; POST `/api/scan` and confirm `journal` stats appear. Stop the app.
- [ ] **Step 5: Commit** `feat: dashboard risk and scorecard panels; docs`.

### Task 10: Final verification and push

- [ ] **Step 1:** Full suite: `python -m pytest tests -q -p no:cacheprovider` → all pass (Node test may skip).
- [ ] **Step 2:** `git push -u origin risk-guards-and-journal` (the user asked for the branch on pareshktank124's repo; never push `main`).
