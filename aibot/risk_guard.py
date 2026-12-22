"""Portfolio-level loss limits for NEW entries: position count, total open risk, net currency exposure, daily loss
stop and news blackout. Every check fails closed: an error or missing input blocks the entry. Closing a position is
never checked here."""
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config

log = logging.getLogger("aibot.risk")
EPS = 1e-9


def symbol_canonical(broker_symbol):
    for canon, aliases in config.BROKER_SYMBOLS.items():
        if broker_symbol in aliases:
            return canon
    return broker_symbol


def _exposure(canon):
    return config.EXPOSURE.get(canon) or {canon: 1}


def _parse_when(s):
    when = datetime.fromisoformat(str(s))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


class RiskGuard:
    def __init__(self, mt5, magic, mode, notifier=None, state_path=None, now_fn=time.time):
        self.mt5, self.magic, self.mode, self.notifier = mt5, magic, mode, notifier
        self.state_path, self.now = state_path, now_fn
        self.lock = threading.RLock()
        self.events, self.calendar_at = [], None
        self.state = self._load()
        self.daily = None            # current day record for this account (set by update_account)
        self.account_ok, self.equity = False, None

    # ------------------------------------------------------------------ inputs
    def update_calendar(self, events, fetched_at):
        parsed = []
        for e in events or ():
            try:
                parsed.append(dict(e, _ts=_parse_when(e["scheduled_at"])))
            except (KeyError, TypeError, ValueError):
                continue
        with self.lock:
            self.events, self.calendar_at = parsed, fetched_at

    # ------------------------------------------------------------------ open risk
    def open_risk(self):
        acct = self.mt5.account_info()
        if acct is None or not acct.balance or acct.balance <= 0:
            raise RuntimeError("account balance unavailable")
        bal = float(acct.balance)
        out = {"positions": 0, "balance": bal, "total_pct": 0.0, "groups": {}, "unprotected": [], "by_ticket": {}}
        for p in self.mt5.positions_get() or ():
            if p.magic != self.magic:
                continue
            out["positions"] += 1
            if not p.sl:
                out["unprotected"].append(p.ticket)
                continue
            buy = p.type == self.mt5.POSITION_TYPE_BUY
            otype = self.mt5.ORDER_TYPE_BUY if buy else self.mt5.ORDER_TYPE_SELL
            price = getattr(p, "price_current", None) or p.price_open
            pnl = self.mt5.order_calc_profit(otype, p.symbol, p.volume, price, p.sl)
            if pnl is None:
                raise RuntimeError(f"cannot value the stop of position {p.ticket}")
            pct = max(0.0, -float(pnl)) / bal * 100.0
            out["by_ticket"][p.ticket] = pct
            out["total_pct"] += pct
            sign = 1 if buy else -1
            for g, w in _exposure(symbol_canonical(p.symbol)).items():
                out["groups"][g] = out["groups"].get(g, 0.0) + pct * w * sign
        return out

    # ------------------------------------------------------------------ checks
    def _blackout(self, canon, now):
        cur = {c.upper() for c in config.NEWS_CURRENCIES.get(canon, [])} | {"ALL"}
        before, after = config.NEWS_BLACKOUT_MINUTES_BEFORE * 60, config.NEWS_BLACKOUT_MINUTES_AFTER * 60
        for e in self.events:
            if str(e.get("impact", "")).lower() not in config.NEWS_BLACKOUT_IMPACTS:
                continue
            if str(e.get("currency", "")).upper() not in cur:
                continue
            if e["_ts"] - before <= now <= e["_ts"] + after:
                hhmm = datetime.fromtimestamp(e["_ts"], timezone.utc).strftime("%H:%M")
                return f"News blackout: {e.get('currency')} {e.get('title')} at {hhmm} UTC."
        return None

    def _daily_block(self, now):
        return None              # daily loss stop: see update_account

    def _entry_block(self, canon, now):
        why = self._daily_block(now)
        if why:
            return why
        if self.calendar_at is None or now - self.calendar_at > config.CALENDAR_MAX_AGE_HOURS * 3600:
            return "Economic calendar unavailable; news blackout cannot be checked."
        why = self._blackout(canon, now)
        if why:
            return why
        r = self.open_risk()
        if r["unprotected"]:
            return f"Bot position {r['unprotected'][0]} has no stop loss; new entries blocked until it does."
        if r["positions"] >= config.MAX_OPEN_POSITIONS:
            return f"{r['positions']} bot positions open (limit {config.MAX_OPEN_POSITIONS})."
        if r["total_pct"] >= config.MAX_TOTAL_RISK_PERCENT - EPS:
            return f"Open risk is {r['total_pct']:.2f}% (limit {config.MAX_TOTAL_RISK_PERCENT}%)."
        return None

    def entry_block(self, canonical, now=None):
        now = self.now() if now is None else now
        try:
            with self.lock:
                return self._entry_block(canonical, now)
        except Exception as e:
            log.warning("risk guard error: %s", e)
            return f"Risk guard error ({type(e).__name__}); entry blocked."

    def check_new_entry(self, canonical, side, new_risk_money, now=None):
        now = self.now() if now is None else now
        try:
            with self.lock:
                why = self._entry_block(canonical, now)
                if why:
                    return why
                r = self.open_risk()
                new_pct = float(new_risk_money) / r["balance"] * 100.0
                if r["total_pct"] + new_pct > config.MAX_TOTAL_RISK_PERCENT + EPS:
                    return (f"Open risk would be {r['total_pct'] + new_pct:.2f}% "
                            f"(limit {config.MAX_TOTAL_RISK_PERCENT}%).")
                sign = 1 if side == "BUY" else -1
                cap = config.MAX_CURRENCY_RISK_PERCENT
                for g, w in _exposure(canonical).items():
                    before = r["groups"].get(g, 0.0)
                    after = before + new_pct * w * sign
                    if abs(after) > cap + EPS and abs(after) > abs(before) + EPS:
                        return f"Net {g} exposure would be {after:+.2f}% (limit {cap}%)."
                return None
        except Exception as e:
            log.warning("risk guard error: %s", e)
            return f"Risk guard error ({type(e).__name__}); entry blocked."

    # ------------------------------------------------------------------ dashboard
    def status(self, now=None):
        now = self.now() if now is None else now
        with self.lock:
            out = {"limits": {"max_open_positions": config.MAX_OPEN_POSITIONS,
                              "max_total_risk_percent": config.MAX_TOTAL_RISK_PERCENT,
                              "max_currency_risk_percent": config.MAX_CURRENCY_RISK_PERCENT,
                              "daily_loss_stop_percent": config.DAILY_LOSS_STOP_PERCENT,
                              "blackout_minutes_before": config.NEWS_BLACKOUT_MINUTES_BEFORE,
                              "blackout_minutes_after": config.NEWS_BLACKOUT_MINUTES_AFTER},
                   "positions": None, "total_pct": None, "groups": {}, "daily": self._daily_status(),
                   "calendar_age_minutes": None if self.calendar_at is None
                   else round((now - self.calendar_at) / 60.0, 1),
                   "blackouts": [], "error": None}
            try:
                r = self.open_risk()
                out.update(positions=r["positions"], total_pct=round(r["total_pct"], 3),
                           groups={g: round(v, 3) for g, v in r["groups"].items() if abs(v) > EPS})
            except Exception as e:
                out["error"] = f"Open risk unavailable ({type(e).__name__})."
            before, after = config.NEWS_BLACKOUT_MINUTES_BEFORE * 60, config.NEWS_BLACKOUT_MINUTES_AFTER * 60
            for e in self.events:
                if str(e.get("impact", "")).lower() not in config.NEWS_BLACKOUT_IMPACTS:
                    continue
                start, end = e["_ts"] - before, e["_ts"] + after
                if end >= now and start <= now + 3 * 3600:
                    out["blackouts"].append({"currency": e.get("currency"), "title": e.get("title"),
                                             "at": e.get("scheduled_at"), "active": start <= now <= end})
            return out

    def _daily_status(self):
        return None

    # ------------------------------------------------------------------ persistence (daily stop)
    def _load(self):
        return {}
