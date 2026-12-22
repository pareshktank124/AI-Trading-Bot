from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from aibot import config
from aibot.mock_mt5 import MockMT5
from aibot.risk_guard import RiskGuard, symbol_canonical
from conftest import TUE, Clock

MAGIC = 8765001
CONTRACT = {"EURUSDm": 100000, "GBPUSDm": 100000, "AUDUSDm": 100000, "USDCHFm": 100000, "BTCUSDm": 1,
            "ETHUSDm": 1, "FOOBAR": 100000}
_ticket = [9000]


def add_pos(mt5, sym, side="BUY", risk_pct=1.0, price=1.1, sl=None, magic=MAGIC, vol=0.1):
    """Bot position whose distance to the stop risks `risk_pct` of a 10 000 balance."""
    _ticket[0] += 1
    if sl is None:
        dist = risk_pct / 100 * 10000 / (vol * CONTRACT[sym])
        sl = price - dist if side == "BUY" else price + dist
    p = NS(ticket=_ticket[0], symbol=sym, type=0 if side == "BUY" else 1, volume=vol, price_open=price,
           price_current=price, sl=sl, tp=0.0, profit=0.0, swap=0.0, magic=magic, comment="", time=int(TUE))
    mt5.positions.append(p)
    return p


def event(at, currency="USD", impact="High", title="CPI m/m"):
    return {"kind": "scheduled_event", "scheduled_at": at, "currency": currency, "title": title, "impact": impact}


@pytest.fixture
def env():
    clock = Clock()
    mt5 = MockMT5(now_fn=clock)
    g = RiskGuard(mt5, MAGIC, "demo", now_fn=clock)
    g.update_calendar([], clock())
    return g, mt5, clock


def test_symbol_canonical():
    assert symbol_canonical("EURUSDm") == "EURUSD" and symbol_canonical("NAS100") == "NASDAQ"
    assert symbol_canonical("FOOBAR") == "FOOBAR"


def test_max_positions_blocks_at_limit(env):
    g, mt5, clock = env
    add_pos(mt5, "EURUSDm", risk_pct=0.2); add_pos(mt5, "BTCUSDm", risk_pct=0.2, price=95000)
    assert g.entry_block("NASDAQ") is None
    add_pos(mt5, "ETHUSDm", "SELL", risk_pct=0.2, price=3500)
    why = g.entry_block("NASDAQ")
    assert why and "3" in why


def test_total_risk_cap(env):
    g, mt5, clock = env
    add_pos(mt5, "EURUSDm", "BUY", 1.0); add_pos(mt5, "BTCUSDm", "BUY", 1.0, price=95000)
    assert g.check_new_entry("NASDAQ", "BUY", 100.0) is None          # 2 % + 1 % = 3 %
    assert g.check_new_entry("NASDAQ", "BUY", 101.0)                  # 3.01 %


def test_currency_stacking_blocked_and_netting_allowed(env):
    g, mt5, clock = env
    add_pos(mt5, "EURUSDm", "BUY", 1.0); add_pos(mt5, "GBPUSDm", "BUY", 1.0)       # USD -2 %
    why = g.check_new_entry("AUDUSD", "BUY", 50.0)
    assert why and "USD" in why
    assert g.check_new_entry("USDCHF", "BUY", 50.0) is None                         # reduces USD short


def test_crypto_one_group(env):
    g, mt5, clock = env
    add_pos(mt5, "BTCUSDm", "BUY", 1.5, price=95000)
    why = g.check_new_entry("ETHUSD", "BUY", 100.0)
    assert why and "CRYPTO" in why


def test_unprotected_position_blocks_everything(env):
    g, mt5, clock = env
    p = add_pos(mt5, "EURUSDm", "BUY", 1.0, sl=0.0)
    for n in ("NASDAQ", "BTCUSD", "EURUSD"):
        why = g.entry_block(n)
        assert why and str(p.ticket) in why


def test_locked_profit_stop_counts_zero(env):
    g, mt5, clock = env
    add_pos(mt5, "EURUSDm", "BUY", price=1.1, sl=1.105)
    add_pos(mt5, "GBPUSDm", "SELL", price=1.27, sl=1.26)
    r = g.open_risk()
    assert r["total_pct"] == 0 and r["positions"] == 2


def test_unknown_symbol_position_counted(env):
    g, mt5, clock = env
    mt5.order_calc_profit = lambda otype, name, vol, a, b: (b - a) * vol * 100000 * (1 if otype == 0 else -1)
    add_pos(mt5, "FOOBAR", "BUY", 0.5)
    r = g.open_risk()
    assert r["positions"] == 1 and "FOOBAR" in r["groups"] and abs(r["total_pct"] - 0.5) < 1e-9


def test_foreign_positions_ignored(env):
    g, mt5, clock = env
    mt5.add_foreign_position("EURUSDm")
    assert g.open_risk()["positions"] == 0 and g.entry_block("EURUSD") is None


def test_calc_profit_none_fails_closed(env):
    g, mt5, clock = env
    add_pos(mt5, "EURUSDm", "BUY", 1.0)
    mt5.order_calc_profit = lambda *a: None
    why = g.entry_block("NASDAQ")
    assert why and why.startswith("Risk guard error")
    assert g.check_new_entry("NASDAQ", "BUY", 10.0).startswith("Risk guard error")


def test_blackout_window_edges(env):
    g, mt5, clock = env
    T = datetime(2026, 12, 1, 12, 30, tzinfo=timezone.utc).timestamp()
    g.update_calendar([event("2026-12-01T12:30+00:00"), event("2026-12-01T12:30+00:00", "EUR", "Medium"),
                       event("2026-12-01T20:00+00:00", "All", title="Holiday"),
                       event("2026-12-01T22:00+00:00", "JPY")], T - 3600)
    assert g.entry_block("EURUSD", T - 16 * 60) is None
    why = g.entry_block("EURUSD", T - 15 * 60)
    assert why and why.startswith("News blackout: USD CPI m/m at 12:30 UTC")
    assert g.entry_block("EURUSD", T + 15 * 60)
    assert g.entry_block("EURUSD", T + 16 * 60) is None
    H = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc).timestamp()
    assert g.entry_block("NASDAQ", H) and "Holiday" in g.entry_block("NASDAQ", H)
    J = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc).timestamp()
    assert g.entry_block("EURUSD", J) is None and g.entry_block("USDJPY", J)


def test_blackout_offset_timezone(env):
    g, mt5, clock = env
    now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp()
    g.update_calendar([event("2026-12-01T05:10-05:00")], now)
    assert g.entry_block("EURUSD", now)


def test_stale_or_missing_calendar_blocks(env):
    g, mt5, clock = env
    now = clock()
    g.update_calendar([], None)
    assert "calendar" in g.entry_block("EURUSD", now).lower()
    g.update_calendar([], now - 12 * 3600 - 1)
    assert g.entry_block("EURUSD", now)
    g.update_calendar([], now - 11 * 3600)
    assert g.entry_block("EURUSD", now) is None


def test_status_lists_blackouts_and_limits(env):
    g, mt5, clock = env
    now = clock()
    g.update_calendar([event(datetime.fromtimestamp(now + 3600, timezone.utc).isoformat(timespec="minutes")),
                       event(datetime.fromtimestamp(now + 5 * 3600, timezone.utc).isoformat(timespec="minutes"))], now)
    st = g.status(now)
    assert st["limits"]["max_open_positions"] == config.MAX_OPEN_POSITIONS
    assert len(st["blackouts"]) == 1 and st["blackouts"][0]["active"] is False
    assert st["calendar_age_minutes"] == 0
