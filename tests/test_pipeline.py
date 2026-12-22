from aibot import agents, config
from conftest import *


def run(eng):
    assert eng.run_scan_blocking("test")
    return by(eng)


def test_all_twelve_instruments_listed_in_order():
    eng, *_ = make()
    run(eng)
    assert [i["canonical"] for i in eng.state()["instruments"]] == config.INSTRUMENTS and len(config.INSTRUMENTS) == 12


def test_weekend_only_crypto_is_analysed():
    clock = Clock(SAT)
    eng, mt5, ai, *_ = make(clock=clock, ai=FakeAI())
    b = run(eng)
    elig = {n for n, i in b.items() if i["eligibility"]["ok"]}
    assert elig == {"BTCUSD", "ETHUSD"}
    assert "Weekend" in b["EURUSD"]["eligibility"]["reason"]
    assert set(ai.payloads["news"]["instruments"]) == {"BTCUSD", "ETHUSD"}


def test_all_ineligible_makes_zero_ai_calls_weekend():
    clock = Clock(SAT)
    mt5 = MockMT5(now_fn=clock)
    eng, _, ai, *_ = make(clock=clock, mt5=mt5)
    mt5.stale = {"BTCUSDm", "ETHUSDm"}
    b = run(eng)
    assert ai.total == 0 and eng.cycle["ai_calls"] == 0
    assert all(not i["eligibility"]["ok"] for i in b.values())      # all stay visible with a reason
    assert all(i["eligibility"]["reason"] for i in b.values())


def test_all_ineligible_zero_ai_calls_weekday_stale():
    mt5 = MockMT5(now_fn=Clock())
    eng, _, ai, *_ = make(mt5=mt5)
    mt5.stale = {config.BROKER_SYMBOLS[n][0] for n in config.INSTRUMENTS}
    b = run(eng)
    assert ai.total == 0 and "Stale quote" in b["EURUSD"]["eligibility"]["reason"]


def test_stale_quote_skips_only_that_symbol():
    mt5 = MockMT5(now_fn=Clock())
    eng, _, ai, *_ = make(mt5=mt5)
    mt5.stale = {"GBPUSDm"}
    b = run(eng)
    assert not b["GBPUSD"]["eligibility"]["ok"] and b["EURUSD"]["eligibility"]["ok"]
    assert "GBPUSD" not in ai.payloads["news"]["instruments"]


def test_missing_symbol_reports_reason():
    mt5 = MockMT5(now_fn=Clock()); mt5.missing = {"USTECm"}
    eng, *_ = make(mt5=mt5)
    b = run(eng)
    assert "No broker symbol found" in b["NASDAQ"]["eligibility"]["reason"]


def test_closed_candles_only_excludes_forming_bar():
    eng, mt5, *_ = make()
    seen = []
    orig = mt5.copy_rates_from_pos
    mt5.copy_rates_from_pos = lambda n, tf, start, count: (seen.append(start), orig(n, tf, start, count))[1]
    run(eng)
    assert seen and set(seen) == {1}


def test_neutral_news_valid_setup_reaches_risk_manager_and_fills():
    ai = FakeAI(tech=long_for(["EURUSD"]))
    eng, mt5, ai, notifier, _ = make(ai=ai)
    b = run(eng)
    assert ai.calls == {"news": 1, "technical": 1, "risk": 1}
    assert b["EURUSD"]["news"]["bias"] == "NEUTRAL"
    assert ai.payloads["risk"]["candidates"]["EURUSD"]["setup"] == "LONG"
    assert b["EURUSD"]["execution"]["status"] == "FILLED"
    pos = mt5.positions[0]
    assert pos.magic == eng.s.magic and pos.sl and pos.tp                      # broker-side protection attached
    assert len(notifier.sent) == 1 and "TRADE EXECUTED SUCCESSFULLY" in notifier.sent[0] and "DEMO" in notifier.sent[0]


def test_wait_result_skips_risk_manager_and_keeps_reason():
    eng, mt5, ai, *_ = make()
    b = run(eng)
    assert ai.calls["risk"] == 0 and b["EURUSD"]["technical"]["setup"] == "WAIT"
    assert "no trigger" in b["EURUSD"]["status_text"] and mt5.calls.get("order_send", 0) == 0


def test_invalid_stops_rejected_with_reason():
    def bad(p):
        d = p["instruments"]["EURUSD"]
        return {"instruments": {"EURUSD": {"setup": "LONG", "reason": "r", "entry": d["ask"], "stop_loss": d["ask"] + 0.01, "take_profit": d["ask"] + 0.02}}}
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=bad))
    b = run(eng)
    t = b["EURUSD"]["technical"]
    assert t["setup"] == "REJECTED" and "stop loss below entry" in t["reject_reason"]
    assert ai.calls["risk"] == 0 and mt5.calls.get("order_send", 0) == 0


def test_reward_risk_below_threshold_rejected():
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"], rr=1.2)))
    t = run(eng)["EURUSD"]["technical"]
    assert t["setup"] == "REJECTED" and "below the 1.5:1" in t["reject_reason"] and ai.calls["risk"] == 0


def test_non_finite_and_string_prices_rejected():
    for bad in (float("nan"), float("inf"), -1, "1.1", True, None):
        r = agents.validate_technical({"instruments": {"X": {"setup": "LONG", "entry": bad, "stop_loss": 1, "take_profit": 3}}}, ["X"], {"X": (1, 1)}, {"X": 1})
        assert r["X"]["setup"] == "REJECTED"


def test_malformed_and_missing_outputs_never_approve():
    assert agents.validate_decisions({}, {"A": {"setup": "LONG"}}, {})["A"]["action"] == "NONE"
    assert agents.validate_decisions({"decisions": {"A": {"action": "BUY NOW"}}}, {"A": {"setup": "LONG"}}, {})["A"]["action"] == "NONE"
    assert agents.validate_technical("garbage", ["A"], {"A": (1, 1)}, {"A": 1})["A"]["setup"] == "MISSING"
    n = agents.validate_news({"instruments": {"A": {"bias": "NEUTRAL", "reason": "x"}, "B": {"bias": "??"}}}, ["A", "B", "C"])
    assert n["A"]["bias"] == "NEUTRAL" and n["B"]["bias"] == "UNAVAILABLE" and n["C"]["bias"] == "UNAVAILABLE"


def test_confidence_optional_and_validated():
    r = agents.validate_technical({"instruments": {"A": {"setup": "LONG", "entry": 10, "stop_loss": 9, "take_profit": 12, "confidence": 140}}},
                                  ["A"], {"A": (10, 10)}, {"A": 1})
    assert r["A"]["setup"] == "LONG" and r["A"]["confidence"] is None


def test_all_news_providers_down_stops_at_news_stage():
    eng, mt5, ai, *_ = make(news=FakeNews(fail=True))
    b = run(eng)
    assert eng.cycle["news_failed"] and ai.total == 0
    assert "could not complete its news stage" in eng.state()["pipeline"][0]["summary"]


def test_news_model_failure_marks_unavailable_not_neutral_and_cycle_continues():
    ai = FakeAI(news=agents.AIError("news: DeepSeek HTTP 500"), tech=long_for(["EURUSD"]))
    eng, mt5, ai, *_ = make(ai=ai)
    b = run(eng)
    assert b["EURUSD"]["news"]["bias"] == "UNAVAILABLE"
    assert b["EURUSD"]["execution"]["status"] == "FILLED"      # unavailable news is not a veto


def test_at_most_three_ai_calls_per_cycle():
    eng, _, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD", "GBPUSD", "BTCUSD"])))
    run(eng)
    assert ai.total == 3 == eng.cycle["ai_calls"]


def test_risk_setting_captured_for_whole_cycle():
    def tech(p):
        eng.set_controls(risk=0.5)          # changed mid-cycle: must not affect this cycle
        return long_for(["EURUSD"])(p)
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=tech))
    run(eng)
    assert eng.cycle["risk_percent"] == config.RISK_PERCENT and eng.risk == 0.5
    assert eng.cycle["instruments"][0]["execution"]["risk_percent"] == config.RISK_PERCENT


def test_observe_mode_never_sends():
    eng, mt5, *_ = make(mode="observe", ai=FakeAI(tech=long_for(["EURUSD"])))
    b = run(eng)
    assert b["EURUSD"]["execution"]["status"] == "OBSERVE_ONLY" and mt5.calls.get("order_send", 0) == 0


def test_audit_log_written_without_secrets(tmp_path):
    eng, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])), settings_kw={"deepseek_api_key": "sk-SECRET123"})
    eng.audit_path = tmp_path / "a.jsonl"
    eng.note("leak sk-SECRET123")
    run(eng)
    txt = eng.audit_path.read_text()
    assert "sk-SECRET123" not in txt and '"EURUSD"' in txt and "pullback to EMA20" in txt
    assert "sk-SECRET123" not in str(eng.state())


# ---------------------------------------------------------------- risk guard wiring
def soon(minutes, currency="USD", impact="High"):
    at = datetime.fromtimestamp(TUE + minutes * 60, timezone.utc).isoformat(timespec="minutes")
    return {"kind": "scheduled_event", "scheduled_at": at, "currency": currency, "title": "CPI m/m", "impact": impact}


def test_blackout_drops_instrument_before_ai():
    eng, mt5, ai, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])), news=FakeNews(calendar=[soon(5)]))
    b = run(eng)
    assert ai.total == 0 and "order_send" not in mt5.calls
    eligible = [i for i in b.values() if i["eligibility"]["ok"]]
    assert eligible and all(status_text(i).startswith("Blocked: News blackout") for i in eligible)
    assert "risk limits" in eng.cycle["summary"].lower()


def test_blocked_instrument_excluded_from_payload():
    eng, mt5, ai, *_ = make(news=FakeNews(calendar=[soon(5, "JPY")]))
    b = run(eng)
    sent = ai.payloads["news"]["instruments"]
    assert "USDJPY" not in sent and "EURUSD" in sent
    assert b["USDJPY"]["blocked"].startswith("News blackout")


def test_state_exposes_risk():
    eng, *_ = make()
    eng.refresh_account()
    st = eng.state()
    assert st["risk"]["limits"]["max_open_positions"] == 3 and st["risk"]["daily"]["stopped"] is False


# ---------------------------------------------------------------- journal wiring
def test_cycle_records_valid_setups_only():
    eng, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    run(eng)
    st = eng.journal.stats("demo")
    assert st["open"] == 1 and eng.state()["journal"]["open"] == 1
    row = eng.journal.rows("demo")[0]
    assert row["canonical"] == "EURUSD" and row["taken"] == 1 and row["atr"] > 0


def test_observe_mode_records_not_taken():
    eng, mt5, *_ = make(mode="observe", ai=FakeAI(tech=long_for(["EURUSD"])))
    run(eng)
    row = eng.journal.rows("observe")[0]
    hit = [{"time": row["created_at"], "high": row["tp"] + 0.001, "low": row["entry"], "close": row["tp"]}]
    eng.journal.score("EURUSD", "observe", hit, row["created_at"] + 900)
    assert eng.journal.stats("observe")["not_taken"]["wins"] == 1


def test_cycle_scores_with_utc_candles():
    eng, mt5, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    seen = {}
    real = eng.journal.score
    def spy(canon, mode, candles, now):
        seen[canon] = (candles, now)
        return real(canon, mode, candles, now)
    eng.journal.score = spy
    run(eng)
    candles, now = seen["EURUSD"]
    assert candles[-1]["time"] < now <= candles[-1]["time"] + 2 * 900       # server offset removed


def test_journal_error_does_not_break_cycle():
    eng, *_ = make(ai=FakeAI(tech=long_for(["EURUSD"])))
    def boom(*a, **k): raise RuntimeError("disk full")
    eng.journal.record = boom
    b = run(eng)
    assert b["EURUSD"]["execution"]["status"] == "FILLED"
    assert any("Journal error" in l["msg"] for l in eng.state()["log"])
