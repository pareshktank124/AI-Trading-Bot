"""Synthetic stand-in for the MetaTrader5 module (preview mode and tests). No network, no credentials."""
import hashlib
import math
import random
import time
from types import SimpleNamespace as NS

SPECS = {  # name: (base, digits, contract_size, vol_min, vol_step, vol_max, vol)
    "EURUSDm": (1.0850, 5, 100000, .01, .01, 200, .0006), "GBPUSDm": (1.2700, 5, 100000, .01, .01, 200, .0007),
    "USDJPYm": (150.0, 3, 100000, .01, .01, 200, .08), "USDCHFm": (0.8800, 5, 100000, .01, .01, 200, .0005),
    "USDCADm": (1.3600, 5, 100000, .01, .01, 200, .0006), "AUDUSDm": (0.6600, 5, 100000, .01, .01, 200, .0005),
    "NZDUSDm": (0.6100, 5, 100000, .01, .01, 200, .0005), "XAUUSDm": (2650.0, 2, 100, .01, .01, 50, 2.0),
    "BTCUSDm": (95000.0, 2, 1, .01, .01, 20, 140.0), "ETHUSDm": (3500.0, 2, 1, .01, .01, 200, 9.0),
    "USOILm": (70.0, 3, 1000, .01, .01, 100, .09), "USTECm": (21000.0, 2, 1, .1, .1, 100, 18.0),
}


class MockMT5:
    TIMEFRAME_M15, TIMEFRAME_D1 = 15, 16408
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP, ORDER_TIME_GTC = 1, 6, 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    SYMBOL_FILLING_FOK, SYMBOL_FILLING_IOC = 1, 2
    SYMBOL_TRADE_MODE_FULL = 4
    DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
    ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_CONTEST, ACCOUNT_TRADE_MODE_REAL = 0, 1, 2
    ACCOUNT_MARGIN_MODE_RETAIL_NETTING, ACCOUNT_MARGIN_MODE_EXCHANGE, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0, 1, 2
    TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL, TRADE_RETCODE_PLACED = 10009, 10010, 10008
    TRADE_RETCODE_REJECT, TRADE_RETCODE_TIMEOUT, TRADE_RETCODE_REQUOTE = 10006, 10012, 10004

    def __init__(self, server_offset=3 * 3600, balance=10000.0, trade_mode=0, margin_mode=2, login=900001,
                 server="Preview-Demo", seed=0, now_fn=time.time):
        self.now_fn, self.server_offset, self.seed = now_fn, server_offset, seed
        self.balance, self.trade_mode, self.margin_mode = balance, trade_mode, margin_mode
        self.login, self.server = login, server
        self.positions, self.deals, self._ticket = [], [], 5000
        self.calls = {}
        self.stale = set()            # broker symbols with stale quotes
        self.missing = set()          # broker symbols that do not exist
        self.history_len = 300
        self.terminal_trade_allowed = True
        self.send_script = []         # queued order_send results (SimpleNamespace or Exception)
        self.check_script = []        # queued order_check results
        self.trend = {}               # symbol -> drift multiplier for synthetic candles
        self.tick_spread_mult = 1.0
        self.last_request = None
        self.quote_override = {}      # broker symbol -> (bid, ask) for tests

    def _c(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1

    # --- connection -------------------------------------------------------
    def initialize(self, *a, **k): self._c("initialize"); return True
    def shutdown(self): self._c("shutdown")
    def last_error(self): return (1, "Success")
    def terminal_info(self): self._c("terminal_info"); return NS(trade_allowed=self.terminal_trade_allowed, connected=True)

    def account_info(self):
        self._c("account_info")
        eq = self.balance + sum(p.profit for p in self.positions)
        return NS(login=self.login, server=self.server, balance=self.balance, equity=eq, currency="USD",
                  trade_mode=self.trade_mode, margin_mode=self.margin_mode, trade_allowed=True, trade_expert=True)

    # --- symbols ------------------------------------------------------------
    def _spec(self, name):
        return SPECS.get(name)

    def symbol_info(self, name):
        self._c("symbol_info")
        s = self._spec(name)
        if s is None or name in self.missing:
            return None
        base, digits, contract, vmin, vstep, vmax, vol = s
        point = 10 ** -digits
        return NS(name=name, digits=digits, point=point, trade_tick_size=point, trade_tick_value=1.0,
                  trade_contract_size=contract, volume_min=vmin, volume_step=vstep, volume_max=vmax,
                  trade_stops_level=10, trade_freeze_level=0, trade_mode=4, filling_mode=3, visible=True)

    def symbol_select(self, name, enable=True): return True

    def _price(self, name, ts):
        base, digits, *_rest, vol = self._spec(name)
        r = random.Random(f"{name}{self.seed}{int(ts // 900)}")
        drift = self.trend.get(name, 0.0)
        return max(base * 0.2, base + math.sin(ts / 40000.0 + len(name)) * vol * 25 + drift * vol * (ts % 86400) / 900.0 * 0.3
                   + r.gauss(0, vol * 0.3))

    def symbol_info_tick(self, name):
        self._c("symbol_info_tick")
        s = self._spec(name)
        if s is None or name in self.missing:
            return None
        now = self.now_fn()
        t = int(now) + self.server_offset - (3600 if name in self.stale else 0)
        if name in self.quote_override:
            bid, ask = self.quote_override[name]
            return NS(time=t, bid=bid, ask=ask, time_msc=t * 1000)
        mid = self._price(name, now)
        half = s[6] * 0.05 * self.tick_spread_mult
        return NS(time=t, bid=round(mid - half, s[1]), ask=round(mid + half, s[1]), time_msc=t * 1000)

    def copy_rates_from_pos(self, name, tf, start, count):
        self._c("copy_rates_from_pos")
        s = self._spec(name)
        if s is None or name in self.missing:
            return None
        step = 900 if tf == self.TIMEFRAME_M15 else 86400
        n = min(count, self.history_len if tf == self.TIMEFRAME_M15 else 100)
        last_open = int(self.now_fn() // step) * step - step * start
        out = []
        vol = s[6] * (1.0 if tf == self.TIMEFRAME_M15 else 6.0)
        for i in range(n):
            t = last_open - (n - 1 - i) * step
            r = random.Random(f"{name}{self.seed}{tf}{t}")
            o = self._price(name, t) if tf == self.TIMEFRAME_M15 else self._price(name, t + 43200)
            c = o + r.gauss(0, vol * 0.6)
            h = max(o, c) + abs(r.gauss(0, vol * 0.5))
            l = min(o, c) - abs(r.gauss(0, vol * 0.5))
            out.append({"time": t + self.server_offset, "open": round(o, s[1]), "high": round(h, s[1]),
                        "low": round(l, s[1]), "close": round(c, s[1]), "tick_volume": 50 + r.randint(0, 400)})
        return out

    # --- trading -------------------------------------------------------------
    def order_calc_profit(self, otype, name, vol, p_open, p_close):
        self._c("order_calc_profit")
        s = self._spec(name)
        if s is None:
            return None
        d = 1 if otype == self.ORDER_TYPE_BUY else -1
        profit = (p_close - p_open) * vol * s[2] * d
        return profit / p_close if name.startswith("USDJPY") else profit

    def positions_get(self, symbol=None, ticket=None):
        self._c("positions_get")
        ps = [p for p in self.positions if (symbol is None or p.symbol == symbol) and (ticket is None or p.ticket == ticket)]
        return tuple(ps)

    def orders_get(self, symbol=None, ticket=None):
        self._c("orders_get")
        return ()

    def order_check(self, req):
        self._c("order_check")
        if self.check_script:
            r = self.check_script.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return NS(retcode=0, comment="Done")

    def order_send(self, req):
        self._c("order_send")
        self.last_request = dict(req)
        if req.get("action") == self.TRADE_ACTION_SLTP:
            r = self.send_script.pop(0) if self.send_script else NS(retcode=10009, comment="Done", request_id=1)
            if isinstance(r, Exception):
                raise r
            if r is not None and r.retcode == 10009:
                for p in self.positions:
                    if p.ticket == req.get("position"):
                        p.sl, p.tp = req.get("sl", p.sl), req.get("tp", p.tp)
                        break
                else:
                    return NS(retcode=10036, comment="Position doesn't exist", request_id=1)
            return r
        if self.send_script:
            r = self.send_script.pop(0)
            if isinstance(r, Exception):
                raise r
            if r is None:
                return None
            if r.retcode in (10009, 10010):
                self._apply(req, getattr(r, "volume", req["volume"]), getattr(r, "price", req["price"]))
            return r
        tick = self.symbol_info_tick(req["symbol"])
        price = tick.ask if req["type"] == self.ORDER_TYPE_BUY else tick.bid
        deal = self._apply(req, req["volume"], price)
        return NS(retcode=10009, deal=deal, order=deal + 1, volume=req["volume"], price=price, comment="Done", request_id=1)

    def _apply(self, req, vol, price):
        self._ticket += 1
        deal = self._ticket
        if req.get("position"):
            self.positions = [p for p in self.positions if p.ticket != req["position"]]
            self.deals.append(NS(ticket=deal, entry=1, magic=req.get("magic", 0), profit=0.0, commission=0.0, swap=0.0,
                                 fee=0.0, time=int(self.now_fn()), symbol=req["symbol"]))
        else:
            self.positions.append(NS(ticket=deal + 1000, symbol=req["symbol"], type=req["type"], volume=vol,
                                     price_open=price, sl=req.get("sl", 0.0), tp=req.get("tp", 0.0), profit=0.0,
                                     swap=0.0, magic=req.get("magic", 0), comment=req.get("comment", ""),
                                     time=int(self.now_fn()), price_current=price))
        return deal

    def history_deals_get(self, t_from, t_to, **k):
        self._c("history_deals_get")
        return tuple(self.deals)

    def add_foreign_position(self, symbol, ptype=0, volume=0.1, magic=0):
        self._ticket += 1
        p = NS(ticket=self._ticket, symbol=symbol, type=ptype, volume=volume, price_open=1.0, sl=0.0, tp=0.0,
               profit=0.0, swap=0.0, magic=magic, comment="manual", time=int(self.now_fn()), price_current=1.0)
        self.positions.append(p)
        return p
