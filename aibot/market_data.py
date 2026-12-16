"""MT5 market reads and per-symbol eligibility. Works with the real MetaTrader5 module or a mock."""
import logging
import math
import time
from datetime import datetime, timezone

from . import config, market

log = logging.getLogger("aibot.data")


def to_candles(rates):
    return [{"time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
             "low": float(r["low"]), "close": float(r["close"]),
             "volume": int(r["tick_volume"])} for r in (rates if rates is not None else [])]


class ServerClock:
    """MT5 tick times are in broker server time. Offsets are whole hours; they are either fixed in config or
    detected once from a live 24/7 quote. A detected offset only changes after several consecutive agreeing
    estimates, so a frozen feed (which looks like a different timezone) cannot silently disable stale checks."""

    def __init__(self, fixed_hours=None):
        self.fixed = None if fixed_hours is None else int(fixed_hours * 3600)
        self.offset = self.fixed or 0
        self.ok = self.fixed is not None
        self.calibrated_at = 0.0
        self._pending, self._pending_n = None, 0

    def calibrate(self, ticks, now_ts):
        self.calibrated_at = now_ts
        if self.fixed is not None:
            return True
        best = None
        for t in ticks:
            raw = t.time - now_ts
            snapped = round(raw / 3600.0) * 3600
            if best is None or abs(raw - snapped) < best[0]:
                best = (abs(raw - snapped), snapped)
        if not best or best[0] > 120 or not min(config.AUTO_OFFSET_HOURS) * 3600 <= best[1] <= max(config.AUTO_OFFSET_HOURS) * 3600:
            return self.ok
        est = best[1]
        if not self.ok:
            self.offset, self.ok = est, True
        elif est == self.offset:
            self._pending, self._pending_n = None, 0
        elif est == self._pending:
            self._pending_n += 1
            if self._pending_n >= config.OFFSET_CHANGE_CONFIRMATIONS:
                self.offset, self._pending, self._pending_n = est, None, 0
        else:
            self._pending, self._pending_n = est, 1
        return self.ok

    def age(self, tick_time, now_ts):
        return now_ts + self.offset - tick_time


class MarketData:
    def __init__(self, mt5, clock=None):
        self.mt5 = mt5
        self.clock = clock or ServerClock(config.BROKER_UTC_OFFSET_HOURS)
        self._seen = {}
        self.resolved = {}

    def resolve_symbol(self, canonical):
        cands = config.BROKER_SYMBOLS.get(canonical, [canonical])
        for name in cands:
            info = self.mt5.symbol_info(name)
            if info is not None:
                if not getattr(info, "visible", True):
                    self.mt5.symbol_select(name, True)
                self.resolved[canonical] = name
                return name, None
        return None, f"No broker symbol found (tried {', '.join(cands)}). Edit BROKER_SYMBOLS in config.py."

    def calibrate_clock(self, now_ts=None):
        now_ts = now_ts or time.time()
        if self.clock.ok and self.clock.calibrated_at and now_ts - self.clock.calibrated_at < 3600:
            return
        ticks = []
        for canonical in ("BTCUSD", "ETHUSD", "EURUSD"):
            name = self.resolved.get(canonical) or self.resolve_symbol(canonical)[0]
            tick = self.mt5.symbol_info_tick(name) if name else None
            if tick is not None and tick.time:
                ticks.append(tick)
        if not self.clock.calibrate(ticks, now_ts):
            log.warning("Could not calibrate broker server time; quote ages may be unreliable.")

    def fresh_quote(self, broker_symbol, now_ts=None):
        """Returns (tick, None) or (None, reason)."""
        now_ts = now_ts or time.time()
        tick = self.mt5.symbol_info_tick(broker_symbol)
        if tick is None or not tick.time:
            return None, "No quote available from MT5."
        bid, ask = float(tick.bid), float(tick.ask)
        if not (math.isfinite(bid) and math.isfinite(ask)) or bid <= 0 or ask <= 0 or ask < bid:
            return None, "Quote is unusable (non-positive or crossed bid/ask)."
        if not self.clock.ok:
            return None, "Broker server time is not calibrated, so quote age cannot be judged (set BROKER_UTC_OFFSET_HOURS in config.py)."
        age = self.clock.age(tick.time, now_ts)
        if age > config.QUOTE_MAX_AGE_SECONDS:
            return None, f"Stale quote: {int(age)}s old (limit {config.QUOTE_MAX_AGE_SECONDS}s)."
        key = getattr(tick, "time_msc", 0) or tick.time * 1000      # offset-independent frozen-feed check
        prev = self._seen.get(broker_symbol)
        if prev and prev[0] == key:
            if now_ts - prev[1] > config.QUOTE_MAX_AGE_SECONDS:
                return None, f"Stale quote: unchanged for {int(now_ts - prev[1])}s (limit {config.QUOTE_MAX_AGE_SECONDS}s)."
        else:
            self._seen[broker_symbol] = (key, now_ts)
        return tick, None

    def snapshot(self, canonical, now=None):
        """Eligibility check + data pull for one instrument. No AI/news calls happen before this."""
        now = now or datetime.now(timezone.utc)
        out = {"canonical": canonical, "eligible": False, "reason": None,
               "broker_symbol": None, "bid": None, "ask": None}
        if market.is_weekend_utc(now) and canonical not in config.WEEKEND_SYMBOLS:
            out["reason"] = "Weekend: only BTCUSD and ETHUSD are analysed or traded on Saturday and Sunday (UTC)."
            return out
        name, why = self.resolve_symbol(canonical)
        out["broker_symbol"] = name
        if not name:
            out["reason"] = why
            return out
        tick, why = self.fresh_quote(name, now.timestamp())
        if tick is None:
            out["reason"] = why
            return out
        out["bid"], out["ask"] = float(tick.bid), float(tick.ask)
        m15 = to_candles(self.mt5.copy_rates_from_pos(name, self.mt5.TIMEFRAME_M15, 1, config.M15_FETCH))
        d1 = to_candles(self.mt5.copy_rates_from_pos(name, self.mt5.TIMEFRAME_D1, 1, config.D1_FETCH))
        if len(m15) < config.MIN_M15_CANDLES or len(d1) < config.MIN_D1_CANDLES:
            out["reason"] = (f"Insufficient closed candles (M15 {len(m15)}/{config.MIN_M15_CANDLES}, "
                             f"D1 {len(d1)}/{config.MIN_D1_CANDLES}).")
            return out
        try:
            out["analysis"] = market.analyze(m15, d1, out["bid"], out["ask"])
        except ValueError as e:
            out["reason"] = f"Indicator calculation failed: {e}."
            return out
        out["m15"], out["d1"] = m15, d1
        out["eligible"] = True
        return out
