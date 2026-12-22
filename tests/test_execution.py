from types import SimpleNamespace as NS
from aibot import config, mt5_exec
from conftest import *


def run(eng):
    assert eng.run_scan_blocking("test")
    return by(eng)


def res(code, **k):
    d = dict(retcode=code, comment="x", deal=777, order=778, price=1.1, volume=0.1); d.update(k); return NS(**d)


def test_sizing_rounds_down_and_uses_actual_risk():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    run(eng)
    req = mt5.last_request
    info = mt5.symbol_info("EURUSDm")
    assert abs(req["volume"] * 100 - round(req["volume"] * 100)) < 1e-6                                 # multiple of the 0.01 step
    sl_dist = abs(req["price"] - req["sl"]) + config.DEVIATION_POINTS * info.point
    loss = req["volume"] * sl_dist * info.trade_contract_size
    r = config.RISK_PERCENT / 100
    assert loss <= 10000 * r + 1e-6 and loss > 10000 * r - (0.01 * sl_dist * 100000) - 1e-6
    assert req["sl"] and req["tp"] and req["magic"] == eng.s.magic and req["type"] == mt5.ORDER_TYPE_BUY


def test_minimum_lot_above_risk_is_skipped():
    mt5 = MockMT5(now_fn=Clock(), balance=5.0)
    eng, _, ai, notifier, _ = make(mt5=mt5, ai=FakeAI(tech=long_for(["EURUSD"])))
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "SKIPPED" and "Minimum lot" in ex["detail"] and mt5.calls.get("order_send", 0) == 0 and not notifier.sent


def test_volume_bounds_and_step():
    info = NS(volume_min=0.1, volume_step=0.1, volume_max=5)
    assert mt5_exec.size_volume(100000, 5, 10, info)[0] == 5
    assert mt5_exec.size_volume(1000, 5, 333, info)[0] == 0.1
    assert mt5_exec.size_volume(1000, 5, float("nan"), info)[0] is None


def test_duplicate_position_cannot_be_opened():
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.add_foreign_position("EURUSDm", 0, 0.1, magic=eng.s.magic)       # the bot already holds EURUSD
    ex = run(eng)["EURUSD"]
    assert ex["decision"]["action"] == "NONE" and "already has a position" in ex["decision"]["reason"]
    assert mt5.calls.get("order_send", 0) == 0


def test_positions_changing_between_decision_and_execution_blocks():
    def risk(p):
        mt5.add_foreign_position("EURUSDm", 0, 0.1, magic=eng.s.magic)   # appears after the risk manager looked
        return {"decisions": {"EURUSD": {"action": "OPEN", "reason": "r"}}}
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk=risk))
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "changed" in ex["detail"] and mt5.calls.get("order_send", 0) == 0


def test_manual_trades_protected_on_netting_account():
    mt5 = MockMT5(now_fn=Clock(), margin_mode=0)
    mt5.add_foreign_position("EURUSDm", 0, 0.5, magic=0)
    eng, _, ai, *_ = make(mt5=mt5, ai=FakeAI(tech=long_for(["EURUSD"])))
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "Netting" in ex["detail"] and mt5.calls.get("order_send", 0) == 0


def test_manual_trade_does_not_block_hedging_and_is_never_touched():
    mt5 = MockMT5(now_fn=Clock(), margin_mode=2)
    manual = mt5.add_foreign_position("EURUSDm", 1, 0.5, magic=0)
    eng, _, ai, *_ = make(mt5=mt5, ai=FakeAI(tech=long_for(["EURUSD"])))
    assert run(eng)["EURUSD"]["execution"]["status"] == "FILLED"
    assert manual in mt5.positions
    assert [p for p in eng.exe.bot_positions()] != [] and all(p["ticket"] != manual.ticket for p in eng.exe.bot_positions())


def test_account_switch_pauses_execution():
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    assert eng.exe.account_check()[0]
    mt5.login = 123456                                                   # operator signs into another account
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "Account switch" in ex["detail"] and mt5.calls.get("order_send", 0) == 0
    assert eng.exe.halted and "Account switch" in eng.state()["execution_halted"]
    mt5.login = 900001                                                   # even switching back stays halted
    assert not eng.exe.account_check()[0]


def test_account_type_must_match_mode():
    mt5 = MockMT5(now_fn=Clock(), trade_mode=0)                          # demo account
    eng, _, ai, *_ = make(mode="live", mt5=mt5, ai=FakeAI(tech=long_for(["EURUSD"])))
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "demo" in ex["detail"] and mt5.calls.get("order_send", 0) == 0
    mt5r = MockMT5(now_fn=Clock(), trade_mode=2)
    eng2, *_ = make(mode="demo", mt5=mt5r, ai=FakeAI(tech=long_for(["EURUSD"])))
    assert "real" in run(eng2)["EURUSD"]["execution"]["detail"]


def test_algo_trading_disabled_blocks():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.terminal_trade_allowed = False
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "Algo Trading" in ex["detail"]


def test_entry_drift_blocks_order():
    def tech(p):
        o = long_for(["EURUSD"])(p); d = o["instruments"]["EURUSD"]; atr = p["instruments"]["EURUSD"]["indicators"]["atr14"]
        return o
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=tech))
    orig = mt5.symbol_info_tick
    calls = {"n": 0}
    def moving(name):                      # price jumps after analysis
        t = orig(name); calls["n"] += 1
        if name == "EURUSDm" and calls["n"] > 8:
            t.ask += 0.01; t.bid += 0.01
        return t
    mt5.symbol_info_tick = moving
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] in ("SKIPPED", "BLOCKED")
    assert mt5.calls.get("order_send", 0) == 0


def test_precheck_failure_never_sends():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.check_script = [NS(retcode=10016, comment="Invalid stops")]
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REJECTED" and "10016" in ex["detail"] and mt5.calls.get("order_send", 0) == 0


def test_filling_policy_falls_back_via_order_check():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.check_script = [NS(retcode=10030, comment="unsupported filling"), NS(retcode=0, comment="ok")]
    assert run(eng)["EURUSD"]["execution"]["status"] == "FILLED"


def test_rejected_order_reports_and_sends_no_alert():
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.send_script = [res(10006)]
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REJECTED" and "10006" in ex["detail"] and not notifier.sent and not mt5.positions


def test_timeout_is_unknown_never_duplicated_and_blocks_symbol():
    clock = Clock()
    eng, mt5, ai, notifier, _ = make(clock=clock, ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.send_script = [res(10012)]
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "UNKNOWN" and mt5.calls["order_send"] == 1 and not notifier.sent
    clock.t += 900
    ex2 = run(eng)["EURUSD"]["execution"]                                # next scan must not blindly resend
    assert ex2["status"] == "BLOCKED" and "uncertain" in ex2["detail"] and mt5.calls["order_send"] == 1


def test_exception_and_none_from_order_send_are_unknown():
    for script in ([RuntimeError("boom")], [None]):
        eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
        mt5.send_script = list(script)
        assert run(eng)["EURUSD"]["execution"]["status"] == "UNKNOWN" and not notifier.sent


def test_partial_fill_reported_distinctly():
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    mt5.send_script = [res(10010, volume=0.02)]
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "PARTIAL" and ex["lots"] == 0.02
    assert len(notifier.sent) == 1 and "PARTIALLY FILLED" in notifier.sent[0]


def test_pause_during_cycle_blocks_next_execution_check():
    def risk(p):
        eng.pause_scheduler()
        return {"decisions": {"EURUSD": {"action": "OPEN", "reason": "r"}}}
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk=risk))
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "BLOCKED" and "paused" in ex["detail"] and mt5.calls.get("order_send", 0) == 0


def test_close_action_only_touches_bot_ticket():
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk={"decisions": {"EURUSD": {"action": "CLOSE", "reason": "thesis broken"}}}))
    bot = mt5.add_foreign_position("EURUSDm", 0, 0.1, magic=eng.s.magic)
    manual = mt5.add_foreign_position("EURUSDm", 0, 0.3, magic=0)
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "CLOSED" and bot not in mt5.positions and manual in mt5.positions
    assert mt5.last_request["position"] == bot.ticket and "POSITION CLOSED" in notifier.sent[0]


def reverse_setup(script=None):
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk={"decisions": {"EURUSD": {"action": "REVERSE", "reason": "flip"}}}))
    old = mt5.add_foreign_position("EURUSDm", 1, 0.1, magic=eng.s.magic)      # bot is SHORT, setup is LONG
    if script: mt5.send_script = script
    return eng, mt5, notifier, old


def test_reversal_closes_confirms_flat_then_opens():
    eng, mt5, notifier, old = reverse_setup()
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REVERSED" and old not in mt5.positions
    bot = eng.exe.bot_positions("EURUSDm")
    assert len(bot) == 1 and bot[0]["direction"] == "BUY"
    assert len(notifier.sent) == 2 and "POSITION CLOSED" in notifier.sent[0] and "reversal" in notifier.sent[0] and "TRADE EXECUTED" in notifier.sent[1]


def test_failed_reversal_close_sends_no_new_order():
    eng, mt5, notifier, old = reverse_setup([res(10006)])
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REVERSE_FAILED" and mt5.calls["order_send"] == 1 and old in mt5.positions and not notifier.sent
    assert "no new order was sent" in ex["detail"]


def test_reversal_second_leg_failure_reported_clearly():
    eng, mt5, notifier, old = reverse_setup([res(10009, deal=5, order=6, volume=0.1), res(10006)])
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REVERSE_CLOSED_ONLY" and "second leg failed" in ex["detail"] and "flat" in ex["detail"]
    assert old not in mt5.positions and eng.exe.bot_positions("EURUSDm") == []
    assert len(notifier.sent) == 1 and "POSITION CLOSED" in notifier.sent[0]       # only the confirmed close is alerted


def test_reversal_close_unconfirmed_stops_before_new_order():
    eng, mt5, notifier, old = reverse_setup()
    mt5.send_script = [res(10009, deal=5, order=6, volume=0.1)]
    orig = mt5._apply
    mt5._apply = lambda *a, **k: 5                                         # broker says done but position remains
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REVERSE_FAILED" and mt5.calls["order_send"] == 1


def test_preview_mode_trades_mock_only_and_sends_no_alerts():
    eng, mt5, ai, notifier, _ = make(mode="preview", ai=FakeAI(tech=long_for(["EURUSD"])))
    assert run(eng)["EURUSD"]["execution"]["status"] == "FILLED" and not notifier.sent


def test_filling_candidates_without_symbol_filling_constants(monkeypatch):
    monkeypatch.delattr(MockMT5, "SYMBOL_FILLING_IOC")
    monkeypatch.delattr(MockMT5, "SYMBOL_FILLING_FOK")
    mt5 = MockMT5(now_fn=Clock())
    eng, _, _, _, _ = make(mt5=mt5, ai=FakeAI(tech=long_for(["EURUSD"])))
    assert run(eng)["EURUSD"]["execution"]["status"] == "FILLED"


def test_locked_mt5_forwards_positional_and_keyword_calls():
    from aibot.mt5_exec import LockedMT5
    class Stub:
        def pos_only(self, x, /): return x * 2
        def kw_only(self, *, symbol): return symbol
        def both(self, x, *, symbol): return (x, symbol)
    m = LockedMT5(Stub())
    assert m.pos_only(3) == 6
    assert m.kw_only(symbol="EURUSDm") == "EURUSDm"
    assert m.both(2, symbol="USDCHFm") == (2, "USDCHFm")


# ---------------------------------------------------------------- risk guard at execution
def test_existing_position_still_reviewed_when_blocked():
    at = datetime.fromtimestamp(TUE + 300, timezone.utc).isoformat(timespec="minutes")
    cal = [{"kind": "scheduled_event", "scheduled_at": at, "currency": "USD", "title": "NFP", "impact": "High"}]
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk={"decisions": {"EURUSD": {"action": "REVERSE", "reason": "flip"}}}),
                                     news=FakeNews(calendar=cal))
    old = mt5.add_foreign_position("EURUSDm", 1, 0.1, magic=eng.s.magic)
    old.sl = 1.5                                                     # protected short
    ex = run(eng)["EURUSD"]["execution"]
    assert ex["status"] == "REVERSE_CLOSED_ONLY" and "News blackout" in ex["detail"]
    assert eng.exe.bot_positions("EURUSDm") == []


def test_currency_cap_blocks_third_usd_trade_at_execution():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD", "GBPUSD", "AUDUSD"])))
    b = run(eng)
    assert b["EURUSD"]["execution"]["status"] == "FILLED" and b["GBPUSD"]["execution"]["status"] == "FILLED"
    assert b["AUDUSD"]["execution"]["status"] == "BLOCKED" and "USD" in b["AUDUSD"]["execution"]["detail"]


def test_close_never_blocked_by_daily_stop():
    eng, mt5, ai, notifier, _ = make(ai=FakeAI(tech=long_for(["EURUSD"]), risk={"decisions": {"EURUSD": {"action": "CLOSE", "reason": "exit"}}}))
    bot = mt5.add_foreign_position("EURUSDm", 0, 0.1, magic=eng.s.magic)
    bot.sl = 0.5
    eng.refresh_account()                                            # today's start equity: 10 000
    mt5.balance = 9500
    assert eng.exe.guard.entry_block("NASDAQ").startswith("Daily loss stop")
    assert run(eng)["EURUSD"]["execution"]["status"] == "CLOSED"
