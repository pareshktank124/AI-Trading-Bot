import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pytest

from aibot import agents, config
from aibot.engine import Engine
from aibot.market_data import MarketData
from aibot.mock_mt5 import MockMT5
from aibot.mt5_exec import Executor
from aibot.risk_guard import RiskGuard
from aibot.journal import TradeJournal
from aibot.trailing import TrailingStop
from aibot.engine import status_text
from aibot.settings import Settings

TUE = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp()
SAT = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, t=TUE): self.t = t
    def __call__(self): return self.t


class FakeAI:
    """Scripted model. Each stage may be a dict, a callable(payload)->dict, or an Exception."""
    label = "fake"

    def __init__(self, news=None, tech=None, risk=None):
        self.news, self.tech, self.risk = news, tech, risk
        self.calls = {"news": 0, "technical": 0, "risk": 0}
        self.payloads = {}

    def chat_json(self, stage, system, payload):
        self.calls[stage] += 1
        self.payloads[stage] = payload
        spec = {"news": self.news, "technical": self.tech, "risk": self.risk}[stage]
        out = spec(payload) if callable(spec) else spec
        if isinstance(out, Exception):
            raise out
        return out if out is not None else default(stage, payload)

    @property
    def total(self): return sum(self.calls.values())


def default(stage, p):
    if stage == "news":
        return {"instruments": {n: {"bias": "NEUTRAL", "reason": "thin evidence"} for n in p["instruments"]}}
    if stage == "technical":
        return {"instruments": {n: {"setup": "WAIT", "reason": "no trigger"} for n in p["instruments"]}}
    return {"decisions": {n: {"action": "OPEN", "reason": "valid setup"} for n in p["candidates"]}}


def long_for(names, rr=2.0, sl_mult=1.5):
    def f(p):
        out = {}
        for n in names:
            d = p["instruments"][n]; atr = d["indicators"]["atr14"]; ask = d["ask"]
            out[n] = {"setup": "LONG", "reason": "pullback to EMA20", "entry": ask, "stop_loss": ask - sl_mult * atr,
                      "take_profit": ask + rr * sl_mult * atr, "confidence": 66}
        return {"instruments": out}
    return f


def short_for(names):
    def f(p):
        out = {}
        for n in names:
            d = p["instruments"][n]; atr = d["indicators"]["atr14"]; bid = d["bid"]
            out[n] = {"setup": "SHORT", "reason": "rejection", "entry": bid, "stop_loss": bid + 1.5 * atr, "take_profit": bid - 3 * atr}
        return {"instruments": out}
    return f


class FakeNews:
    def __init__(self, fail=False, calendar=None, clock=None):
        self.fail, self.calendar, self.clock = fail, calendar, clock
    def collect(self, now=None):
        return {"sources": [{"name": "fake", "ok": not self.fail, "fetched_at": "t", "error": "down" if self.fail else None, "count": 1}],
                "all_failed": self.fail, "calendar": self.calendar or [],
                "calendar_fetched_at": self.clock() if self.clock else None, "yields": {}, "headlines": [{"title": "x"}]}


class Notifier:
    enabled = True; last_error = None
    def __init__(self): self.sent = []
    def send(self, m): self.sent.append(m); return True


def make(mode="demo", clock=None, ai=None, news=None, mt5=None, settings_kw=None, notifier=None):
    clock = clock or Clock()
    mt5 = mt5 or MockMT5(now_fn=clock)
    s = Settings(mode=mode, **(settings_kw or {}))
    data = MarketData(mt5)
    notifier = notifier if notifier is not None else Notifier()
    alerts = notifier if mode in ("demo", "live") else None
    guard = RiskGuard(mt5, s.magic, mode, alerts, None, now_fn=clock)
    ex = Executor(mt5, data, mode, s.magic, alerts, now_fn=clock, sleep=lambda x: None, guard=guard)
    ai = ai or FakeAI()
    news = news or FakeNews()
    if getattr(news, "clock", "n/a") is None:
        news.clock = clock
    trailing = TrailingStop(mt5, data, ex, mode, alerts, now_fn=clock)
    eng = Engine(s, mt5, data, ex, ai, news, notifier, clock=clock, guard=guard, journal=TradeJournal(),
                 trailing=trailing)
    try:
        data.calibrate_clock(clock())      # a healthy feed at start-up, as in real use
    except Exception:
        pass                               # e.g. an unreachable MT5 bridge; the engine copes the same way
    return eng, mt5, ai, notifier, clock


@pytest.fixture
def env():
    return make


def by(eng):
    return {i["canonical"]: i for i in eng.cycle["instruments"]}
