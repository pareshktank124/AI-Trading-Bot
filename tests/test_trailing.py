from types import SimpleNamespace as NS

import pytest

from aibot.market_data import MarketData
from aibot.mock_mt5 import MockMT5
from aibot.mt5_exec import Executor
from aibot.trailing import TrailingStop, trail_target
from conftest import Clock, Notifier, make

MAGIC = 8765001
SYM = "EURUSDm"


def setup(mode="demo", side="BUY", open_=1.1000, sl=None, tp=None, atr=0.0010, notifier=True):
    clock = Clock()
    mt5 = MockMT5(now_fn=clock)
    data = MarketData(mt5)
    data.calibrate_clock(clock())
    ex = Executor(mt5, data, mode, MAGIC, now_fn=clock, sleep=lambda x: None)
    n = Notifier() if notifier else None
    ts = TrailingStop(mt5, data, ex, mode, n, now_fn=clock)
    ts._atr = lambda sym, now: atr
    p = mt5.add_foreign_position(SYM, 0 if side == "BUY" else 1, 0.1, magic=MAGIC)
    p.price_open = open_
    p.sl = sl if sl is not None else (1.0985 if side == "BUY" else 1.1015)
    p.tp = tp if tp is not None else (1.1036 if side == "BUY" else 1.0964)
    return ts, mt5, p, n


def quote(mt5, bid, spread=0.0001):
    mt5.quote_override[SYM] = (bid, round(bid + spread, 5))


def sends(mt5):
    return mt5.calls.get("order_send", 0)


def test_trail_target_rule():
    assert trail_target("BUY", 1.1, 1.0985, 1.1004, 1.1005, 0.001) is None
    assert trail_target("BUY", 1.1, 1.0985, 1.1005, 1.1006, 0.001) == pytest.approx(1.1001)
    assert trail_target("BUY", 1.1, 1.0985, 1.1030, 1.1031, 0.001) == pytest.approx(1.1020)
    assert trail_target("BUY", 1.1, 1.1020, 1.1015, 1.1016, 0.001) is None          # never loosens
    assert trail_target("SELL", 1.1, 1.1015, 1.0994, 1.0995, 0.001) == pytest.approx(1.0999)
    assert trail_target("SELL", 1.1, 0.0, 1.0994, 1.0995, 0.001) == pytest.approx(1.0999)   # no stop: any tightens


def test_no_move_below_trigger():
    ts, mt5, p, n = setup()
    quote(mt5, 1.1004)
    assert ts.tick() == [] and sends(mt5) == 0 and p.sl == 1.0985


def test_breakeven_at_half_atr():
    ts, mt5, p, n = setup()
    quote(mt5, 1.1005)
    r = ts.tick()
    assert r[0]["ok"] and p.sl == pytest.approx(1.1001)
    assert mt5.last_request["action"] == mt5.TRADE_ACTION_SLTP and mt5.last_request["tp"] == 1.1036
    assert mt5.last_request["position"] == p.ticket and mt5.last_request["magic"] == MAGIC
    assert len(n.sent) == 1 and n.sent[0] == ("🔒 Profit locked\nDEMO: EURUSDm BUY stop moved to 1.10010 "
                                              "(entry 1.10000).")
    ts.tick()
    assert len(n.sent) == 1


def test_trails_one_atr_and_never_loosens():
    ts, mt5, p, n = setup()
    quote(mt5, 1.1030)
    ts.tick()
    assert p.sl == pytest.approx(1.1020)
    quote(mt5, 1.1015)
    before = sends(mt5)
    assert ts.tick() == [] and sends(mt5) == before and p.sl == pytest.approx(1.1020)


def test_min_step_suppresses_tiny_moves():
    ts, mt5, p, n = setup()
    quote(mt5, 1.1030); ts.tick()
    before = sends(mt5)
    quote(mt5, 1.10305); ts.tick()
    assert sends(mt5) == before
    quote(mt5, 1.1032); ts.tick()
    assert sends(mt5) == before + 1 and p.sl == pytest.approx(1.1022)


def test_short_mirror():
    ts, mt5, p, n = setup(side="SELL")
    quote(mt5, 1.0994)                      # ask 1.0995: 0.5 ATR in profit
    ts.tick()
    assert p.sl == pytest.approx(1.0999)
    quote(mt5, 1.0969)                      # ask 1.0970
    ts.tick()
    assert p.sl == pytest.approx(1.0980)
    assert "SELL stop moved to 1.09990" in n.sent[0] and len(n.sent) == 1


def test_broker_distance_clamp():
    ts, mt5, p, n = setup()
    real = mt5.symbol_info
    mt5.symbol_info = lambda name: NS(**dict(vars(real(name)), trade_stops_level=300))
    quote(mt5, 1.1030)                      # wants 1.1020; broker needs 0.0030 → 1.1000
    ts.tick()
    assert p.sl == pytest.approx(1.1000)
    ts2, mt52, p2, _ = setup()
    real2 = mt52.symbol_info
    mt52.symbol_info = lambda name: NS(**dict(vars(real2(name)), trade_stops_level=300))
    quote(mt52, 1.1010)                     # wants 1.1001; allowed ≤ 1.0980, which does not tighten 1.0985
    assert ts2.tick() == [] and sends(mt52) == 0


def test_foreign_position_untouched():
    ts, mt5, p, n = setup()
    mt5.positions.remove(p)
    f = mt5.add_foreign_position(SYM, 0, 0.1, magic=0)
    f.price_open, f.sl = 1.0900, 1.0850
    quote(mt5, 1.1030)
    assert ts.tick() == [] and sends(mt5) == 0 and f.sl == 1.0850


def test_stale_quote_skips():
    ts, mt5, p, n = setup()
    mt5.stale.add(SYM)
    quote(mt5, 1.1030)
    assert ts.tick() == [] and sends(mt5) == 0


def test_failed_modify_retried_next_tick():
    ts, mt5, p, n = setup()
    mt5.send_script = [NS(retcode=10006, comment="reject")]
    quote(mt5, 1.1030)
    r = ts.tick()
    assert r[0]["ok"] is False and "10006" in r[0]["detail"] and p.sl == 1.0985 and not n.sent
    later = ts.exe.now() + 61
    ts.now = mt5.now_fn = (lambda: later)
    r = ts.tick()
    assert r[0]["ok"] and p.sl == pytest.approx(1.1020)


def test_exception_in_one_position_does_not_stop_others():
    ts, mt5, p, n = setup()
    q = mt5.add_foreign_position("GBPUSDm", 0, 0.1, magic=MAGIC)
    q.price_open, q.sl, q.tp = 1.2000, 1.1985, 1.2036
    mt5.quote_override["GBPUSDm"] = (1.2030, 1.2031)
    quote(mt5, 1.1030)
    mt5.send_script = [RuntimeError("terminal gone")]
    r = ts.tick()
    assert [x["ok"] for x in r] == [False, True] and r[0]["detail"].startswith("Trailing error")


def test_observe_mode_does_nothing():
    ts, mt5, p, n = setup(mode="observe")
    quote(mt5, 1.1030)
    assert ts.tick() == [] and sends(mt5) == 0


def test_already_locked_on_start_no_alert():
    ts, mt5, p, n = setup(sl=1.1005)
    quote(mt5, 1.1030)
    ts.tick()
    assert p.sl == pytest.approx(1.1020) and n.sent == []
    assert ts.status()[0]["locked"] is True


def test_no_notifier_in_preview():
    ts, mt5, p, n = setup(mode="preview", notifier=False)
    quote(mt5, 1.1030)
    assert ts.tick()[0]["ok"] and p.sl == pytest.approx(1.1020)


def test_engine_refresh_runs_trailing():
    eng, mt5, *_ = make()
    bid = mt5.symbol_info_tick(SYM).bid
    p = mt5.add_foreign_position(SYM, 0, 0.1, magic=eng.s.magic)
    p.price_open, p.sl, p.tp = round(bid - 0.0100, 5), round(bid - 0.0200, 5), round(bid + 0.0200, 5)
    eng.refresh_account()
    st = eng.state()["trailing"]
    assert st[0]["ticket"] == p.ticket and st[0]["locked"] is True and p.sl > p.price_open


def test_engine_skips_trailing_when_account_check_fails():
    eng, mt5, *_ = make()
    bid = mt5.symbol_info_tick(SYM).bid
    p = mt5.add_foreign_position(SYM, 0, 0.1, magic=eng.s.magic)
    p.price_open, p.sl, p.tp = round(bid - 0.0100, 5), round(bid - 0.0200, 5), round(bid + 0.0200, 5)
    old = p.sl
    mt5.trade_mode = mt5.ACCOUNT_TRADE_MODE_REAL          # demo mode on a real account: execution not allowed
    eng.refresh_account()
    assert p.sl == old and mt5.calls.get("order_send", 0) == 0


def test_spread_spike_does_not_choke_breakeven():
    ts, mt5, p, n = setup()
    quote(mt5, 1.1006, spread=0.0008)                    # 0.6 ATR in profit but spread is 0.8 ATR
    assert ts.tick() == [] and p.sl == 1.0985
    ts2, mt52, p2, _ = setup(side="SELL")
    quote(mt52, 1.0986, spread=0.0008)                  # ask 1.0994
    assert ts2.tick() == [] and p2.sl == 1.1015
    quote(mt5, 1.1006, spread=0.0001)                   # spread back to normal: break-even goes through
    assert ts.tick()[0]["ok"] and p.sl == pytest.approx(1.1001)


def test_rejected_modify_backs_off_before_retry():
    ts, mt5, p, n = setup()
    mt5.send_script = [NS(retcode=10027, comment="AutoTrading disabled by client")]
    quote(mt5, 1.1030)
    assert ts.tick()[0]["ok"] is False
    before = sends(mt5)
    ts.tick()
    assert sends(mt5) == before                          # no resend 5 s later
    ts.now = lambda: ts.exe.now() + 61
    mt5.now_fn = ts.now
    assert ts.tick(ts.now())[0]["ok"] and p.sl == pytest.approx(1.1020)
