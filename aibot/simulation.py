"""Sim view: a self-contained, scripted playback on mock data. It imports no network, broker or
Telegram code, so it cannot call DeepSeek, submit an MT5 order or send an alert."""
import copy
import threading
import time

from . import config, market
from .engine import STAGES, iso, status_text
from .market_data import to_candles
from .mock_mt5 import MockMT5

SCRIPT = {   # canonical -> scripted outcome (kind, text)
    "EURUSD": ("OPEN_LONG", "Pullback to EMA 20 inside an uptrend; neutral news does not block a valid technical setup."),
    "GBPUSD": ("WAIT", "Price sits directly under daily resistance; waiting for a close above it."),
    "USDJPY": ("LOW_RR", "Breakout idea, but the nearest resistance leaves under 1.5:1 reward-to-risk."),
    "USDCHF": ("WAIT", "Range-bound between EMA 50 and EMA 200 with no trigger candle."),
    "USDCAD": ("RM_SKIP", "Short setup at support-turned-resistance."),
    "AUDUSD": ("STALE", "Quote is 140s old (limit 90s)."),
    "NZDUSD": ("WAIT", "RSI is stretched near 74 after a three-candle run; no entry timing yet."),
    "XAUUSD": ("KEEP", "Trend continuation; existing long already captures it."),
    "BTCUSD": ("REVERSE", "Failed breakout with a bearish engulfing candle back under EMA 20."),
    "ETHUSD": ("WAIT", "Inside bar under resistance; direction unclear."),
    "USOIL": ("STALE", "Quote is 210s old (limit 90s)."),
    "NASDAQ": ("BAD_STOPS", "Setup idea is fine, but the proposed stop is on the wrong side of entry."),
}


class Simulation:
    def __init__(self, real_status=None, delay=0.8):
        self.delay, self.real_status = delay, real_status or (lambda: {})
        self.lock = threading.RLock()
        self.running = False
        self.runs = 0
        self._state = self._idle_state()

    def _idle_state(self):
        return {"view": "sim", "label": "SIMULATION", "mock": True, "running": False, "run_count": self.runs,
                "now": iso(), "account": {"available": True, "balance": 10000.0, "equity": 10000.0, "currency": "USD",
                                           "floating_pnl": 0.0, "realized_pnl_today": 0.0, "mock": True},
                "positions": [], "pipeline": [{"key": k, "name": n, "status": "idle", "summary": ""} for k, n in STAGES],
                "instruments": [{"canonical": n, "broker_symbol": None, "bid": None, "ask": None,
                                 "eligibility": {"ok": True, "reason": None}, "news": None, "technical": None,
                                 "decision": None, "execution": None, "status_text": "Press Run simulation."}
                                for n in config.INSTRUMENTS],
                "log": [], "cycle": None, "ai_calls": 0}

    def state(self):
        with self.lock:
            s = copy.deepcopy(self._state)
        s["real_scheduler"] = self.real_status()
        s["now"] = iso()
        return s

    def _log(self, msg):
        with self.lock:
            self._state["log"].append({"t": iso(), "level": "info", "msg": "[SIM] " + msg})

    def _pipe(self, key, status, summary=""):
        with self.lock:
            for p in self._state["pipeline"]:
                if p["key"] == key:
                    p["status"], p["summary"] = status, summary

    def run_async(self):
        with self.lock:
            if self.running:
                return False
            self.running = True
        threading.Thread(target=self.run, daemon=True, name="sim").start()
        return True

    def run(self, delay=None):
        delay = self.delay if delay is None else delay
        sleep = (lambda: time.sleep(delay)) if delay else (lambda: None)
        with self.lock:
            self.running = True
            self.runs += 1
            self._state = self._idle_state()
            self._state["running"] = True
        try:
            self._play(sleep)
        finally:
            with self.lock:
                self.running = False
                self._state["running"] = False
        return self.state()

    def _play(self, sleep):
        mock = MockMT5(seed=7, server_offset=0)
        mock.trend = {"EURUSDm": 1.0, "BTCUSDm": -1.0}
        by = {}
        self._log("Simulation started. No DeepSeek, MT5 or Telegram calls are made.")
        self._pipe("news", "active", "Checking eligibility…")
        for n in config.INSTRUMENTS:
            sym = config.BROKER_SYMBOLS[n][0]
            tick = mock.symbol_info_tick(sym)
            kind = SCRIPT[n][0]
            inst = {"canonical": n, "broker_symbol": sym, "bid": tick.bid, "ask": tick.ask, "news": None,
                    "technical": None, "decision": None, "execution": None,
                    "eligibility": {"ok": kind != "STALE", "reason": SCRIPT[n][1] if kind == "STALE" else None}}
            if kind != "STALE":
                m15, d1 = (to_candles(mock.copy_rates_from_pos(sym, tf, 1, c))
                           for tf, c in ((mock.TIMEFRAME_M15, 300), (mock.TIMEFRAME_D1, 100)))
                a = market.analyze(m15, d1, tick.bid, tick.ask)
                inst.update(indicators=a["indicators"], rsi=a["indicators"]["rsi14"], rsi_series=a["rsi_series"],
                            levels={"support": a["levels"]["support"], "resistance": a["levels"]["resistance"]},
                            candles=[{"t": c["time"], "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"]}
                                     for c in m15[-50:]], _atr=a["indicators"]["atr14"])
            by[n] = inst
        with self.lock:
            self._state["instruments"] = [dict(by[n], status_text="Eligibility checked.") for n in config.INSTRUMENTS]
        self._log(f"{sum(1 for i in by.values() if i['eligibility']['ok'])}/12 eligible; stale quotes skipped.")
        sleep()
        live = [n for n in config.INSTRUMENTS if by[n]["eligibility"]["ok"]]

        self._pipe("news", "active", "Mock news assessment…")
        sleep()
        for n in live:
            by[n]["news"] = {"status": "ok", "bias": "NEUTRAL" if n in ("EURUSD", "XAUUSD") else
                             ("BEARISH" if n in ("BTCUSD", "USDCAD") else "NEUTRAL"),
                             "reason": "Mock headlines: no decisive evidence either way." if n == "EURUSD"
                             else "Mock calendar: no high-impact event in the next 3 hours."}
        self._pipe("news", "done", f"{len(live)}/{len(live)} assessed (mock)")
        self._push(by, "News assessed.")
        sleep()

        self._pipe("technical", "active", "Mock technical analysis…")
        sleep()
        cands = {}
        for n in live:
            kind, why = SCRIPT[n]
            i = by[n]
            atr, bid, ask = i.pop("_atr"), i["bid"], i["ask"]
            if kind in ("OPEN_LONG", "KEEP"):
                i["technical"] = {"setup": "LONG", "reason": why, "entry": ask, "sl": ask - 1.5 * atr,
                                  "tp": ask + 2.4 * atr, "rr": 1.6, "confidence": 64}
            elif kind in ("RM_SKIP", "REVERSE"):
                i["technical"] = {"setup": "SHORT", "reason": why, "entry": bid, "sl": bid + 1.5 * atr,
                                  "tp": bid - 2.4 * atr, "rr": 1.6, "confidence": 58}
            elif kind == "LOW_RR":
                i["technical"] = {"setup": "REJECTED", "proposed": "LONG", "reason": why,
                                  "reject_reason": "Reward:risk 1.12 is below the 1.5:1 minimum."}
            elif kind == "BAD_STOPS":
                i["technical"] = {"setup": "REJECTED", "proposed": "LONG", "reason": why,
                                  "reject_reason": "LONG needs stop loss below entry and take profit above entry."}
            else:
                i["technical"] = {"setup": "WAIT", "reason": why}
            if i["technical"]["setup"] in ("LONG", "SHORT"):
                cands[n] = i
        self._pipe("technical", "done", f"{len(cands)} valid setups (mock)")
        self._push(by, "Technical setups identified.")
        sleep()

        self._pipe("risk", "active", "Mock risk review…")
        sleep()
        existing = [{"ticket": 9001, "symbol": "XAUUSDm", "direction": "BUY", "volume": 0.2,
                     "open_price": by["XAUUSD"]["bid"] - 6.0, "sl": by["XAUUSD"]["bid"] - 20, "tp": by["XAUUSD"]["bid"] + 30,
                     "profit": 120.0},
                    {"ticket": 9002, "symbol": "BTCUSDm", "direction": "BUY", "volume": 0.05,
                     "open_price": by["BTCUSD"]["bid"] + 800, "sl": by["BTCUSD"]["bid"] - 900, "tp": by["BTCUSD"]["bid"] + 2500,
                     "profit": -40.0}]
        with self.lock:
            self._state["positions"] = existing
            self._state["account"].update(equity=10080.0, floating_pnl=80.0)
        acts = {"OPEN_LONG": ("OPEN", "Flat, valid 1.6:1 setup; neutral news is not a reason to skip."),
                "KEEP": ("KEEP", "Existing long already aligned with the setup."),
                "REVERSE": ("REVERSE", "Existing long conflicts with the failed breakout; reverse to short."),
                "RM_SKIP": ("SKIP", "Concrete issue: entry is directly under a daily pivot with 6 pips of room.")}
        for n in cands:
            a, r = acts[SCRIPT[n][0]]
            by[n]["decision"] = {"action": a, "reason": r}
        self._pipe("risk", "done", ", ".join(f"{n}:{by[n]['decision']['action']}" for n in cands))
        self._push(by, "Risk decisions made.")
        sleep()

        self._pipe("execution", "active", "Mock execution…")
        sleep()
        for n in cands:
            d = by[n]["decision"]["action"]
            t, i = by[n]["technical"], by[n]
            if d == "OPEN":
                lots = 1.25
                i["execution"] = {"status": "FILLED", "detail": "Mock fill confirmed (no real order was sent).",
                                  "side": "BUY", "lots": lots, "fill_price": t["entry"], "sl": t["sl"], "tp": t["tp"],
                                  "deal": 880001, "order": 880002, "mock": True}
                with self.lock:
                    self._state["positions"].append({"ticket": 9003, "symbol": i["broker_symbol"], "direction": "BUY",
                                                     "volume": lots, "open_price": t["entry"], "sl": t["sl"],
                                                     "tp": t["tp"], "profit": 0.0})
            elif d == "REVERSE":
                i["execution"] = {"status": "REVERSED", "detail": "Mock: old long closed and confirmed, new short filled.",
                                  "side": "SELL", "lots": 0.05, "fill_price": t["entry"], "sl": t["sl"], "tp": t["tp"],
                                  "deal": 880011, "mock": True}
                with self.lock:
                    self._state["positions"] = [p for p in self._state["positions"] if p["ticket"] != 9002] + [
                        {"ticket": 9004, "symbol": i["broker_symbol"], "direction": "SELL", "volume": 0.05,
                         "open_price": t["entry"], "sl": t["sl"], "tp": t["tp"], "profit": 0.0}]
            else:
                i["execution"] = {"status": "NO_ORDER", "detail": "No order needed.", "mock": True}
        self._pipe("execution", "done", "1 mock entry, 1 mock reversal")
        self._push(by, "Mock fills confirmed. Nothing was sent to a broker.")
        with self.lock:
            self._state["cycle"] = {"id": self.runs, "summary": "Simulation complete.", "ai_calls": 0, "mode": "sim",
                                    "started_at": iso(), "finished_at": iso()}

    def _push(self, by, msg):
        with self.lock:
            ins = []
            for n in config.INSTRUMENTS:
                i = dict(by[n])
                i["status_text"] = status_text(i)
                ins.append(i)
            self._state["instruments"] = ins
        self._log(msg)
