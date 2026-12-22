"""Break-even + trailing stop for bot positions. Runs in the account loop (every few seconds), pure Python, no AI.

Once a trade is TRAIL_START_ATR in profit its stop moves to entry +/- the current spread (break-even), then it follows
TRAIL_DISTANCE_ATR behind price. A stop is only ever tightened: never loosened, never put on the wrong side of price,
and positions the bot did not open are never touched. MT5 has no server-side trailing stop through the API, so this
only works while the bot is running; the last stop it set stays with the broker either way."""
import logging
import math
import time

from . import config
from .market import atr_series
from .market_data import to_candles

log = logging.getLogger("aibot.trailing")
EPS = 1e-9


def trail_target(direction, open_price, sl, bid, ask, atr):
    """The stop the rule wants, or None when it would not tighten the current stop (sl == 0: no stop yet)."""
    if not atr or atr <= 0:
        return None
    spread = max(0.0, ask - bid)
    start, dist = config.TRAIL_START_ATR * atr, config.TRAIL_DISTANCE_ATR * atr
    if direction == "BUY":
        if bid - open_price < start - EPS:
            return None
        new = max(open_price + spread, bid - dist)
        return new if (not sl or new > sl + EPS) else None
    if open_price - ask < start - EPS:
        return None
    new = min(open_price - spread, ask + dist)
    return new if (not sl or new < sl - EPS) else None


def is_locked(direction, open_price, sl):
    if direction == "BUY":
        return bool(sl) and sl >= open_price - EPS
    return bool(sl) and sl <= open_price + EPS


class TrailingStop:
    def __init__(self, mt5, data, executor, mode, notifier=None, now_fn=time.time):
        self.mt5, self.data, self.exe, self.mode, self.notifier, self.now = mt5, data, executor, mode, notifier, now_fn
        self.seen, self.alerted = set(), set()
        self.atr_cache = {}            # broker symbol -> (M15 bar index, atr)
        self.retry_after = {}          # ticket -> ts; back-off after a rejected or failed stop change
        self.last = []

    def _atr(self, sym, now):
        bar = int(now // 900)
        hit = self.atr_cache.get(sym)
        if hit and hit[0] == bar:
            return hit[1]
        candles = to_candles(self.mt5.copy_rates_from_pos(sym, self.mt5.TIMEFRAME_M15, 1, config.TRAIL_ATR_BARS))
        series = atr_series(candles) if candles else []
        atr = series[-1] if series and series[-1] and math.isfinite(series[-1]) else None
        self.atr_cache[sym] = (bar, atr)
        return atr

    def tick(self, now=None):
        if self.mode == "observe":
            self.last = []
            return []
        now = self.now() if now is None else now
        positions = self.exe.bot_positions()
        results, status = [], []
        for p in positions:
            try:
                r = self._one(p, now)
            except Exception as e:
                log.warning("trailing error on %s: %s", p["symbol"], e)
                r = {"ticket": p["ticket"], "symbol": p["symbol"], "old_sl": p["sl"], "new_sl": None, "ok": False,
                     "detail": f"Trailing error ({type(e).__name__})"}
            if r and not r["ok"]:
                self.retry_after[p["ticket"]] = now + config.TRAIL_RETRY_SECONDS
            if r:
                results.append(r)
            sl = r["new_sl"] if r and r["ok"] else p["sl"]
            status.append({"ticket": p["ticket"], "symbol": p["symbol"], "direction": p["direction"], "sl": sl,
                           "locked": is_locked(p["direction"], p["open_price"], sl)})
        live = {p["ticket"] for p in positions}
        self.seen &= live
        self.alerted &= live
        self.retry_after = {t: v for t, v in self.retry_after.items() if t in live}
        self.last = status
        return results

    def status(self):
        return list(self.last)

    def _one(self, p, now):
        ticket, sym, side, op, sl = p["ticket"], p["symbol"], p["direction"], p["open_price"], p["sl"]
        was_locked = is_locked(side, op, sl)
        if ticket not in self.seen:
            self.seen.add(ticket)
            if was_locked:
                self.alerted.add(ticket)          # locked before we saw it: no alert
        if now < self.retry_after.get(ticket, 0):
            return None
        tick, why = self.data.fresh_quote(sym, now)
        if why:
            return None
        atr = self._atr(sym, now)
        if not atr:
            return None
        bid, ask = float(tick.bid), float(tick.ask)
        if ask - bid > config.TRAIL_MAX_SPREAD_ATR * atr + EPS:
            return None                       # abnormal spread: a break-even now would sit next to the market
        new = trail_target(side, op, sl, bid, ask, atr)
        if new is None:
            return None
        info = self.mt5.symbol_info(sym)
        if info is None:
            return None
        point = info.point
        step = info.trade_tick_size or point
        min_d = max(max(info.trade_stops_level, info.trade_freeze_level) * point, point)
        if side == "BUY":
            new = min(new, bid - min_d)
            new = round(math.floor(round(new / step, 6)) * step, info.digits)
            if sl and new <= sl + EPS:
                return None
            gain = new - sl if sl else float("inf")
        else:
            new = max(new, ask + min_d)
            new = round(math.ceil(round(new / step, 6)) * step, info.digits)
            if sl and new >= sl - EPS:
                return None
            gain = sl - new if sl else float("inf")
        now_locked = is_locked(side, op, new)
        if gain < config.TRAIL_MIN_STEP_ATR * atr - EPS and not (now_locked and not was_locked):
            return None
        req = {"action": self.mt5.TRADE_ACTION_SLTP, "position": ticket, "symbol": sym, "sl": new, "tp": p["tp"],
               "magic": self.exe.magic}
        res = self.mt5.order_send(req)
        out = {"ticket": ticket, "symbol": sym, "old_sl": sl, "new_sl": new, "ok": False, "detail": ""}
        if res is None:
            out["detail"] = "order_send returned nothing; the stop was not changed."
            return out
        if res.retcode != self.mt5.TRADE_RETCODE_DONE:
            out["detail"] = f"Broker rejected the stop change (retcode {res.retcode}: {getattr(res, 'comment', '')})."
            return out
        out.update(ok=True, detail="Stop moved.")
        if now_locked and ticket not in self.alerted:
            self.alerted.add(ticket)
            if self.notifier is not None:
                label = "LIVE" if self.mode == "live" else "DEMO"
                d = info.digits
                self.notifier.send(f"🔒 Profit locked\n{label}: {sym} {side} stop moved to {new:.{d}f} "
                                   f"(entry {op:.{d}f}).")
        return out
