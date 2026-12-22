"""Trade journal: records every valid LONG/SHORT setup the model proposes (traded or not) and scores it later against
closed M15 candles, twice: with the fixed stop/target, and with the break-even + trailing stop rule. Scores are a
candle-level simulation, not broker fills."""
import sqlite3
import threading

from . import config

EPS = 1e-12
FINAL = ("WIN", "LOSS", "EXPIRED")
TAKEN = ("FILLED", "PARTIAL", "REVERSED")

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id INTEGER, mode TEXT, canonical TEXT, broker_symbol TEXT, side TEXT,
    entry REAL, sl REAL, tp REAL, rr REAL, confidence REAL, atr REAL, spread REAL,
    decision TEXT, exec_status TEXT, taken INTEGER, created_at REAL,
    status TEXT, r REAL, trail_status TEXT, trail_r REAL, closed_at REAL
);
CREATE INDEX IF NOT EXISTS signals_open ON signals (mode, canonical, status);
"""


def _expiry_r(side, entry, sl, spread, window):
    if not window:
        return 0.0
    last = window[-1]["close"]
    if side == "LONG":
        return (last - entry) / (entry - sl)
    return (entry - (last + spread)) / (sl - entry)


def score_fixed(side, entry, sl, tp, rr, spread, window):
    """(outcome, r) or (None, None) while unresolved."""
    for k in window:
        if side == "LONG":
            loss, win = k["low"] <= sl, k["high"] >= tp
        else:
            loss, win = k["high"] + spread >= sl, k["low"] + spread <= tp
        if loss:
            return "LOSS", -1.0
        if win:
            return "WIN", float(rr)
    return None, None


def score_trailing(side, entry, sl, tp, rr, spread, atr, window):
    """Replay the break-even + trailing rule on closed candles. The stop as it stood at a candle's open is checked
    first (conservative), then the stop is tightened from that candle's extreme."""
    stop, risk = sl, abs(entry - sl)
    start, dist = config.TRAIL_START_ATR * atr, config.TRAIL_DISTANCE_ATR * atr
    for k in window:
        if side == "LONG":
            if k["low"] <= stop:
                r = (stop - entry) / risk
                return ("WIN" if r > EPS else "LOSS"), r
            if k["high"] >= tp:
                return "WIN", float(rr)
            if atr and k["high"] - entry >= start - EPS:
                stop = max(stop, entry + spread, k["high"] - dist)
        else:
            if k["high"] + spread >= stop:
                r = (entry - stop) / risk
                return ("WIN" if r > EPS else "LOSS"), r
            if k["low"] + spread <= tp:
                return "WIN", float(rr)
            ask_low = k["low"] + spread
            if atr and entry - ask_low >= start - EPS:
                stop = min(stop, entry - spread, ask_low + dist)
    return None, None


def _row(sel):
    n = len(sel)
    wins = sum(1 for s in sel if s["status"] == "WIN")
    losses = sum(1 for s in sel if s["status"] == "LOSS")
    total = round(sum(s["r"] for s in sel), 6)
    trail_total = round(sum(s["trail_r"] or 0.0 for s in sel), 6)
    return {"signals": n, "wins": wins, "losses": losses, "expired": n - wins - losses,
            "win_rate": round(wins / n, 4) if n else None, "avg_r": round(total / n, 4) if n else None,
            "total_r": total, "trail_avg_r": round(trail_total / n, 4) if n else None, "trail_total_r": trail_total}


class TradeJournal:
    def __init__(self, path=":memory:", max_hours=None):
        self.max_hours = max_hours or config.SIGNAL_MAX_HOURS
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.executescript(SCHEMA)

    def record(self, cycle_id, mode, canonical, broker_symbol, tech, bid, ask, atr, decision, execution, now):
        side = tech["setup"]
        if side not in ("LONG", "SHORT"):
            return False
        with self.lock, self.db:
            dup = self.db.execute("SELECT 1 FROM signals WHERE mode=? AND canonical=? AND side=? AND status='OPEN'",
                                  (mode, canonical, side)).fetchone()
            if dup:
                return False
            status = (execution or {}).get("status")
            self.db.execute(
                "INSERT INTO signals (cycle_id, mode, canonical, broker_symbol, side, entry, sl, tp, rr, confidence, atr,"
                " spread, decision, exec_status, taken, created_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'OPEN')",
                (cycle_id, mode, canonical, broker_symbol, side, float(tech["entry"]), float(tech["sl"]),
                 float(tech["tp"]), float(tech["rr"]), tech.get("confidence"), float(atr or 0.0),
                 max(0.0, float(ask) - float(bid)), (decision or {}).get("action"), status,
                 1 if status in TAKEN else 0, float(now)))
        return True

    def score(self, canonical, mode, candles, now):
        horizon = self.max_hours * 3600
        closed = 0
        with self.lock, self.db:
            rows = self.db.execute("SELECT * FROM signals WHERE mode=? AND canonical=? AND status='OPEN'",
                                   (mode, canonical)).fetchall()
            for s in rows:
                c, h = s["created_at"], s["created_at"] + horizon
                if not candles or candles[0]["time"] > c:
                    if candles:
                        self.db.execute("UPDATE signals SET status='GAP', closed_at=? WHERE id=?", (now, s["id"]))
                        closed += 1
                    continue
                window = [k for k in candles if c <= k["time"] < h]
                args = (s["side"], s["entry"], s["sl"], s["tp"], s["rr"], s["spread"])
                fixed, r = score_fixed(*args, window)
                trail, tr = score_trailing(*args, s["atr"], window)
                if now >= h:
                    er = _expiry_r(s["side"], s["entry"], s["sl"], s["spread"], window)
                    if fixed is None:
                        fixed, r = "EXPIRED", er
                    if trail is None:
                        trail, tr = "EXPIRED", er
                done = fixed is not None and trail is not None
                self.db.execute("UPDATE signals SET status=?, r=?, trail_status=?, trail_r=?, closed_at=? WHERE id=?",
                                (fixed if done else "OPEN", r if done else None, trail, tr,
                                 now if done else None, s["id"]))
                closed += 1 if done else 0
        return closed

    def rows(self, mode):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM signals WHERE mode=? ORDER BY id", (mode,))]

    def stats(self, mode):
        rows = self.rows(mode)
        done = [s for s in rows if s["status"] in FINAL]
        inst = {}
        for s in done:
            inst.setdefault(s["canonical"], []).append(s)
        return {"overall": _row(done), "taken": _row([s for s in done if s["taken"]]),
                "not_taken": _row([s for s in done if not s["taken"]]),
                "by_instrument": {n: _row(v) for n, v in sorted(inst.items())},
                "open": sum(1 for s in rows if s["status"] == "OPEN")}
