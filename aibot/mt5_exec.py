"""Deterministic MT5 execution. The model proposes; this module decides whether an order is safe and how big."""
import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config, market, telegram_alerts

log = logging.getLogger("aibot.exec")
OK_CHECK = (0, 10009)
UNKNOWN_CODES = {10008, 10011, 10012, 10031}     # placed/processing error/timeout/no connection: outcome uncertain
UNSUPPORTED_FILLING = 10030


class LockedMT5:
    """Serialises every call into the MT5 module (the dashboard refreshes the account on its own thread)."""

    def __init__(self, mt5):
        self._m, self._lock = mt5, threading.RLock()

    def __getattr__(self, name):
        attr = getattr(self._m, name)
        if not callable(attr):
            return attr

        def wrapped(*a, **k):
            with self._lock:
                if k and a:
                    return attr(*a, **k)
                if k:
                    return attr(**k)
                return attr(*a)
        return wrapped


def step_decimals(step):
    s = f"{step:.10f}".rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


def size_volume(balance, risk_pct, loss_per_lot, info):
    """Round DOWN to the broker step; clamp to max; returns (volume, reason_if_skipped, risk_money)."""
    risk_money = balance * risk_pct / 100.0
    if not (math.isfinite(loss_per_lot) and loss_per_lot > 0):
        return None, "Could not estimate loss per lot from MT5.", risk_money
    step = info.volume_step or info.volume_min
    vol = math.floor(risk_money / loss_per_lot / step + 1e-9) * step
    vol = round(min(vol, info.volume_max), step_decimals(step))
    if vol < info.volume_min - 1e-12:
        return None, (f"Minimum lot {info.volume_min} would risk about {info.volume_min * loss_per_lot:.2f} "
                      f"which exceeds the allowed {risk_money:.2f}."), risk_money
    return vol, None, risk_money


class Executor:
    def __init__(self, mt5, data, mode, magic, notifier=None, now_fn=time.time, sleep=time.sleep, guard=None):
        self.mt5, self.data, self.mode, self.magic, self.guard = mt5, data, mode, magic, guard
        self.notifier, self.now, self.sleep = notifier, now_fn, sleep
        self.bound = None                 # (login, server) first verified in this process
        self.halted = None                # sticky reason (account switch); cleared only by restart
        self.unknown_until = {}           # broker symbol -> ts
        self.account_note = None

    # ------------------------------------------------------------------ account
    @property
    def label(self):
        return {"live": "LIVE", "demo": "DEMO"}.get(self.mode, "PREVIEW")

    def account_check(self):
        """Returns (ok, reason). Binds the first verified account; an account switch halts execution."""
        info = self.mt5.account_info()
        if info is None:
            return False, "MT5 account information is unavailable (terminal signed out?)."
        ident = (info.login, info.server)
        if self.bound and ident != self.bound:
            self.halted = (f"Account switch detected (bound to {self._mask(self.bound)}, terminal now on "
                           f"{self._mask(ident)}). Order submission is paused until the app restarts.")
            log.error(self.halted)
        if self.halted:
            return False, self.halted
        if self.mode in ("demo", "live"):
            want = self.mt5.ACCOUNT_TRADE_MODE_DEMO if self.mode == "demo" else self.mt5.ACCOUNT_TRADE_MODE_REAL
            if info.trade_mode != want:
                kind = {0: "demo", 1: "contest", 2: "real"}.get(info.trade_mode, "unknown")
                return False, f"Execution mode is {self.mode} but the signed-in MT5 account is {kind}."
        if self.bound is None:
            self.bound = ident
            log.info("Execution bound to account %s", self._mask(ident))
        return True, None

    @staticmethod
    def _mask(ident):
        login = str(ident[0])
        return f"…{login[-3:]} @ {ident[1]}"

    def bot_positions(self, broker_symbol=None):
        ps = self.mt5.positions_get(symbol=broker_symbol) if broker_symbol else self.mt5.positions_get()
        out = []
        for p in ps or ():
            if p.magic != self.magic:
                continue
            out.append({"ticket": p.ticket, "symbol": p.symbol,
                        "direction": "BUY" if p.type == self.mt5.POSITION_TYPE_BUY else "SELL",
                        "volume": p.volume, "open_price": p.price_open, "sl": p.sl, "tp": p.tp,
                        "price_current": getattr(p, "price_current", p.price_open),
                        "profit": p.profit + getattr(p, "swap", 0.0), "comment": p.comment,
                        "opened": int(p.time)})
        return out

    def account_snapshot(self):
        info = self.mt5.account_info()
        if info is None:
            return {"available": False, "reason": "MT5 account data unavailable."}
        positions = self.bot_positions()
        now = datetime.now(timezone.utc)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        realized = None
        try:
            deals = self.mt5.history_deals_get(day0 - timedelta(days=1), now + timedelta(days=1))
            if deals is not None:
                off = self.data.clock.offset
                realized = sum(d.profit + d.commission + d.swap + getattr(d, "fee", 0.0) for d in deals
                               if d.magic == self.magic and d.time >= day0.timestamp() + off)
        except Exception:
            log.exception("realized P&L read failed")
        return {"available": True, "balance": info.balance, "equity": info.equity, "currency": info.currency,
                "floating_pnl": sum(p["profit"] for p in positions), "realized_pnl_today": realized,
                "account_type": {0: "demo", 1: "contest", 2: "real"}.get(info.trade_mode, "unknown"),
                "account_ref": self._mask((info.login, info.server)), "positions": positions}

    # ------------------------------------------------------------------ checks
    def _permissions(self, sym):
        t = self.mt5.terminal_info()
        if t is None or not t.trade_allowed:
            return "Algo Trading is disabled in the MT5 terminal (enable the toolbar button and Tools > Options > Expert Advisors > Allow algorithmic trading)."
        a = self.mt5.account_info()
        if a is None or not a.trade_allowed or not getattr(a, "trade_expert", True):
            return "Trading is not permitted on this account for expert advisors/API."
        s = self.mt5.symbol_info(sym)
        if s is None or s.trade_mode != self.mt5.SYMBOL_TRADE_MODE_FULL:
            return f"Trading on {sym} is not fully enabled by the broker."
        return None

    def _eligible_now(self, canonical, sym):
        if market.is_weekend_utc(datetime.fromtimestamp(self.now(), timezone.utc)) and canonical not in config.WEEKEND_SYMBOLS:
            return None, "Weekend: this instrument cannot be traded on Saturday/Sunday (UTC)."
        tick, why = self.data.fresh_quote(sym, self.now())
        return tick, why

    def preflight(self, canonical, sym, expected_tickets, gate):
        """Everything that must hold before ANY submission. Returns reason string or None."""
        g = gate()
        if g:
            return g
        ok, why = self.account_check()
        if not ok:
            return why
        if self.unknown_until.get(sym, 0) > self.now():
            return "A previous submission on this symbol had an uncertain outcome; blocked until it is resolved."
        why = self._permissions(sym)
        if why:
            return why
        _, why = self._eligible_now(canonical, sym)
        if why:
            return why
        mine = self.bot_positions(sym)
        if {p["ticket"] for p in mine} != set(expected_tickets):
            return "Bot positions on this instrument changed since the decision; no order sent."
        info = self.mt5.account_info()
        orders = self.mt5.orders_get(symbol=sym) or ()
        if any(o.magic == self.magic for o in orders):
            return "The bot already has a pending order on this symbol."
        if info.margin_mode != self.mt5.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING:   # netting/exchange: orders would merge
            foreign_pos = [p for p in (self.mt5.positions_get(symbol=sym) or ()) if p.magic != self.magic]
            foreign_ord = [o for o in orders if o.magic != self.magic]
            if foreign_pos or foreign_ord:
                return "Netting account with manual or other-strategy exposure on this symbol; skipped to protect it."
        return None

    # ------------------------------------------------------------------ order plumbing
    def _filling_candidates(self, info):
        # Real MetaTrader5 omits SYMBOL_FILLING_FOK (1) and SYMBOL_FILLING_IOC (2).
        ioc = getattr(self.mt5, "SYMBOL_FILLING_IOC", 2)
        fok = getattr(self.mt5, "SYMBOL_FILLING_FOK", 1)
        c = []
        if info.filling_mode & ioc:
            c.append(self.mt5.ORDER_FILLING_IOC)
        if info.filling_mode & fok:
            c.append(self.mt5.ORDER_FILLING_FOK)
        return c + [self.mt5.ORDER_FILLING_RETURN]

    def _precheck(self, req, info):
        """order_check across supported filling policies. Returns (request, None) or (None, reason)."""
        last = "order_check returned nothing."
        for fill in self._filling_candidates(info):
            req = dict(req, type_filling=fill)
            res = self.mt5.order_check(req)
            if res is None:
                last = "order_check returned nothing."
                break
            if res.retcode in OK_CHECK:
                return req, None
            last = f"order_check rejected the order (retcode {res.retcode}: {getattr(res, 'comment', '')})."
            if res.retcode != UNSUPPORTED_FILLING:
                break
        return None, last

    def _send(self, req):
        """Returns (kind, result, note). kind in FILLED/PARTIAL/REJECTED/UNKNOWN. Never retries."""
        try:
            res = self.mt5.order_send(req)
        except Exception as e:
            return "UNKNOWN", None, f"order_send raised {type(e).__name__}; outcome uncertain."
        if res is None:
            return "UNKNOWN", None, f"order_send returned nothing ({self.mt5.last_error()}); outcome uncertain."
        rc = res.retcode
        if rc == self.mt5.TRADE_RETCODE_DONE:
            return "FILLED", res, ""
        if rc == self.mt5.TRADE_RETCODE_DONE_PARTIAL:
            return "PARTIAL", res, "Broker filled only part of the volume."
        if rc in UNKNOWN_CODES:
            return "UNKNOWN", res, f"Broker retcode {rc} ({getattr(res, 'comment', '')}); outcome uncertain."
        return "REJECTED", res, f"Broker rejected the order (retcode {rc}: {getattr(res, 'comment', '')})."

    def _deal_price(self, res, fallback):
        p = getattr(res, "price", 0) or 0
        return p if p > 0 else fallback

    # ------------------------------------------------------------------ open / close
    def _open(self, canonical, sym, cand, risk_pct, gate, ctx):
        mt5 = self.mt5
        info = mt5.symbol_info(sym)
        tick, why = self._eligible_now(canonical, sym)
        if why:
            return {"status": "BLOCKED", "detail": why}
        buy = cand["setup"] == "LONG"
        price = tick.ask if buy else tick.bid
        atr = cand.get("atr") or 0
        if atr and abs(cand["entry"] - price) > config.MAX_ENTRY_DRIFT_ATR * atr:
            return {"status": "SKIPPED", "detail": f"Entry drift: proposed {cand['entry']} vs live {price} exceeds {config.MAX_ENTRY_DRIFT_ATR} ATR."}
        tick_size = info.trade_tick_size or info.point
        rnd = lambda v: round(round(v / tick_size) * tick_size, info.digits)
        sl, tp = rnd(cand["sl"]), rnd(cand["tp"])
        dev = config.DEVIATION_POINTS
        worst = price + dev * info.point if buy else price - dev * info.point
        risk_d, reward_d = (worst - sl, tp - worst) if buy else (sl - worst, worst - tp)
        if risk_d <= 0 or reward_d <= 0:
            return {"status": "SKIPPED", "detail": "After rounding and deviation the stop or target is on the wrong side of the executable price."}
        stops = max(info.trade_stops_level, info.trade_freeze_level) * info.point
        if (buy and (price - sl < stops or tp - price < stops)) or (not buy and (sl - price < stops or price - tp < stops)):
            return {"status": "SKIPPED", "detail": f"Stop or target is closer than the broker minimum distance ({stops:.{info.digits}f})."}
        rr = reward_d / risk_d
        if rr < config.MIN_REWARD_RISK:
            return {"status": "SKIPPED", "detail": f"Actual reward:risk after rounding and {dev}-point deviation is {rr:.2f}, below {config.MIN_REWARD_RISK}."}
        otype = mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL
        pnl = mt5.order_calc_profit(otype, sym, 1.0, worst, sl)
        loss = abs(pnl) if pnl is not None else float("nan")
        bal = mt5.account_info().balance
        vol, why, risk_money = size_volume(bal, risk_pct, loss, info)
        if why:
            return {"status": "SKIPPED", "detail": why}
        if self.guard is not None:
            why = self.guard.check_new_entry(canonical, "BUY" if buy else "SELL", vol * loss, self.now())
            if why:
                return {"status": "BLOCKED", "detail": why}
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": vol, "type": otype, "price": price,
               "sl": sl, "tp": tp, "deviation": dev, "magic": self.magic, "comment": "AiBot",
               "type_time": mt5.ORDER_TIME_GTC}
        req, why = self._precheck(req, info)
        if why:
            return {"status": "REJECTED", "detail": why}
        g = gate()                                   # last look before the request leaves
        if g:
            return {"status": "BLOCKED", "detail": g}
        kind, res, note = self._send(req)
        out = {"status": kind, "detail": note, "side": "BUY" if buy else "SELL", "lots": vol, "sl": sl, "tp": tp,
               "risk_money": round(risk_money, 2), "risk_percent": risk_pct, "retcode": getattr(res, "retcode", None)}
        if kind in ("FILLED", "PARTIAL"):
            fill_vol = getattr(res, "volume", 0) or vol
            out.update(fill_price=self._deal_price(res, price), lots=fill_vol, order=res.order, deal=res.deal)
            pos = [p for p in self.bot_positions(sym) if p["direction"] == out["side"]]
            if pos:
                p = pos[-1]
                out["position"] = p["ticket"]
                out["protection_verified"] = bool(p["sl"]) and bool(p["tp"])
            out["detail"] = note or "Filled by broker."
            self._alert_entry(out, sym, info, ctx, kind == "PARTIAL")
        elif kind == "UNKNOWN":
            self.unknown_until[sym] = self.now() + config.UNKNOWN_BLOCK_SECONDS
            seen = [p for p in self.bot_positions(sym) if p["direction"] == out["side"]]
            out["detail"] += (" A matching bot position is now visible in MT5; verify manually." if seen
                              else " No matching position visible yet; verify in MT5 before acting. This symbol is blocked.")
        return out

    def _close(self, sym, pos, gate, ctx, reversal=False):
        mt5 = self.mt5
        info = mt5.symbol_info(sym)
        tick = mt5.symbol_info_tick(sym)
        if tick is None:
            return {"status": "REJECTED", "detail": "No quote available to close the position."}
        buy = pos["direction"] == "BUY"
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": pos["volume"], "position": pos["ticket"],
               "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY, "price": tick.bid if buy else tick.ask,
               "deviation": config.DEVIATION_POINTS, "magic": self.magic, "comment": "AiBot close",
               "type_time": mt5.ORDER_TIME_GTC}
        req, why = self._precheck(req, info)
        if why:
            return {"status": "REJECTED", "detail": why, "ticket": pos["ticket"]}
        g = gate()
        if g:
            return {"status": "BLOCKED", "detail": g, "ticket": pos["ticket"]}
        kind, res, note = self._send(req)
        out = {"status": kind, "detail": note, "ticket": pos["ticket"], "side": pos["direction"], "lots": pos["volume"]}
        if kind == "UNKNOWN":
            self.unknown_until[sym] = self.now() + config.UNKNOWN_BLOCK_SECONDS
            return out
        if kind in ("FILLED", "PARTIAL"):
            out.update(close_price=self._deal_price(res, req["price"]), deal=res.deal)
            for _ in range(config.CLOSE_CONFIRM_TRIES):
                if not mt5.positions_get(ticket=pos["ticket"]):
                    out["status"] = "CLOSED" if kind == "FILLED" else "PARTIAL"
                    break
                self.sleep(config.CLOSE_CONFIRM_SLEEP)
            else:
                out["status"], out["detail"] = "CLOSE_UNCONFIRMED", "Close was sent but MT5 still shows the position."
            if out["status"] == "CLOSED":
                self._alert_close(out, sym, info, ctx, reversal)
        return out

    # ------------------------------------------------------------------ alerts
    def _alerts_on(self):
        return self.mode in ("demo", "live") and self.notifier is not None

    def _alert_entry(self, o, sym, info, ctx, partial):
        if not self._alerts_on():
            return
        self.notifier.send(telegram_alerts.format_entry({
            "broker_symbol": sym, "side": o["side"], "fill_price": o["fill_price"], "sl": o["sl"], "tp": o["tp"],
            "digits": info.digits, "confidence": ctx.get("confidence"), "account_label": self.label,
            "lots": o["lots"], "deal": o["deal"], "tech_reason": ctx.get("tech_reason"),
            "news_reason": ctx.get("news_reason"), "risk_reason": ctx.get("risk_reason"), "partial": partial}))

    def _alert_close(self, o, sym, info, ctx, reversal):
        if not self._alerts_on():
            return
        self.notifier.send(telegram_alerts.format_close({
            "broker_symbol": sym, "side": o["side"], "lots": o["lots"], "close_price": o["close_price"],
            "digits": info.digits, "account_label": self.label, "deal": o["deal"],
            "reason": ctx.get("risk_reason"), "reversal": reversal}))

    # ------------------------------------------------------------------ public entry point
    def execute(self, canonical, sym, cand, decision, expected_tickets, risk_pct, gate, ctx):
        act = decision["action"]
        if act in ("SKIP", "KEEP", "NONE"):
            return {"status": "NO_ORDER", "detail": {"SKIP": "Risk manager skipped.", "KEEP": "Existing position kept.",
                                                      "NONE": "No valid decision."}[act]}
        if self.mode == "observe":
            return {"status": "OBSERVE_ONLY", "detail": f"Observe mode: would have sent {act}; no order submitted."}
        why = self.preflight(canonical, sym, expected_tickets, gate)
        if why:
            return {"status": "BLOCKED", "detail": why}
        mine = self.bot_positions(sym)
        if act == "CLOSE":
            legs = [self._close(sym, p, gate, ctx) for p in mine]
            ok = all(l["status"] == "CLOSED" for l in legs)
            return {"status": "CLOSED" if ok else "CLOSE_FAILED", "legs": legs,
                    "detail": "Position closed and confirmed." if ok else "; ".join(l["detail"] for l in legs if l["status"] != "CLOSED")}
        if act == "OPEN":
            return self._open(canonical, sym, cand, risk_pct, gate, ctx)
        # REVERSE: close first, confirm flat, re-check, then open
        legs = [self._close(sym, p, gate, ctx, reversal=True) for p in mine]
        if not all(l["status"] == "CLOSED" for l in legs) or self.bot_positions(sym):
            return {"status": "REVERSE_FAILED", "legs": legs,
                    "detail": "Reversal stopped: the existing position was not confirmed closed, so no new order was sent. "
                              + "; ".join(l["detail"] for l in legs if l["status"] != "CLOSED")}
        why = self.preflight(canonical, sym, [], gate)
        if why:
            return {"status": "REVERSE_CLOSED_ONLY", "legs": legs,
                    "detail": f"Old position closed and confirmed, but the new entry was not sent: {why}"}
        new = self._open(canonical, sym, cand, risk_pct, gate, ctx)
        legs.append(dict(new, kind="open"))
        if new["status"] in ("FILLED", "PARTIAL"):
            return dict(new, status="REVERSED" if new["status"] == "FILLED" else "PARTIAL", legs=legs,
                        detail="Old position closed; new position confirmed by MT5.")
        return {"status": "REVERSE_CLOSED_ONLY", "legs": legs, "detail":
                f"Old position closed and confirmed, but the second leg failed ({new['status']}): {new['detail']} The instrument is flat."}
