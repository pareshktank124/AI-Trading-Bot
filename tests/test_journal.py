import pytest

from aibot.journal import TradeJournal
from conftest import TUE

C = TUE           # signal time
H = 48 * 3600


def long_tech(entry=1.1000, sl=1.0985, tp=1.1036, rr=2.4):
    return {"setup": "LONG", "entry": entry, "sl": sl, "tp": tp, "rr": rr, "confidence": 60, "reason": "x"}


def short_tech(entry=1.1000, sl=1.1015, tp=1.0964, rr=2.4):
    return {"setup": "SHORT", "entry": entry, "sl": sl, "tp": tp, "rr": rr, "confidence": 60, "reason": "x"}


def bars(*hlc, start=C):
    """Candles from (high, low, close) tuples, one per 15 minutes starting at `start`."""
    return [{"time": start + i * 900, "high": h, "low": l, "close": c} for i, (h, l, c) in enumerate(hlc)]


def rec(j, tech, mode="demo", canon="EURUSD", spread=0.0001, atr=0.0010, status="FILLED", now=C):
    bid = tech["entry"] if tech["setup"] == "SHORT" else tech["entry"] - spread
    return j.record(1, mode, canon, canon + "m", tech, bid, bid + spread, atr, {"action": "OPEN"},
                    {"status": status}, now)


def only(j, mode="demo"):
    rows = j.rows(mode)
    assert len(rows) == 1
    return rows[0]


def test_long_win():
    j = TradeJournal()
    rec(j, long_tech())
    assert j.score("EURUSD", "demo", bars((1.1010, 1.0995, 1.1005), (1.1040, 1.1001, 1.1035)), C + 1800) == 1
    r = only(j)
    assert r["status"] == "WIN" and r["r"] == pytest.approx(2.4)


def test_long_loss():
    j = TradeJournal()
    rec(j, long_tech())
    j.score("EURUSD", "demo", bars((1.1003, 1.0984, 1.0990)), C + 900)
    r = only(j)
    assert r["status"] == "LOSS" and r["r"] == -1


def test_short_win_uses_spread():
    j = TradeJournal()
    rec(j, short_tech(), spread=0.0002)
    j.score("EURUSD", "demo", bars((1.1005, 1.0964, 1.0970)), C + 900)      # low at tp, but ask = low + spread
    assert only(j)["status"] == "OPEN"
    j.score("EURUSD", "demo", bars((1.1005, 1.0964, 1.0970), (1.0990, 1.0961, 1.0965)), C + 1800)
    assert only(j)["status"] == "WIN"


def test_same_candle_counts_loss():
    j = TradeJournal()
    rec(j, long_tech())
    j.score("EURUSD", "demo", bars((1.1040, 1.0980, 1.1000)), C + 900)
    assert only(j)["status"] == "LOSS"


def test_expired_after_48h_with_partial_r():
    j = TradeJournal()
    rec(j, long_tech(), atr=0.0100)                                        # big ATR: trailing never arms
    n = H // 900
    candles = bars(*[(1.1010, 1.0990, 1.1000)] * (n - 1) + [(1.1020, 1.1010, 1.1018)])
    j.score("EURUSD", "demo", candles, C + H)
    r = only(j)
    assert r["status"] == "EXPIRED" and r["r"] == pytest.approx(0.0018 / 0.0015, abs=1e-9)
    assert r["trail_status"] == "EXPIRED"


def test_still_open_before_48h():
    j = TradeJournal()
    rec(j, long_tech())
    assert j.score("EURUSD", "demo", bars((1.1003, 1.0995, 1.1000)), C + 3600) == 0
    assert only(j)["status"] == "OPEN"


def test_gap_excluded():
    j = TradeJournal()
    rec(j, long_tech())
    j.score("EURUSD", "demo", bars((1.1040, 1.1001, 1.1035), start=C + 900), C + 3600)
    assert only(j)["status"] == "GAP"
    assert j.stats("demo")["overall"]["signals"] == 0 and j.stats("demo")["open"] == 0


def test_candle_before_signal_ignored():
    j = TradeJournal()
    rec(j, long_tech())
    j.score("EURUSD", "demo", bars((1.1003, 1.0980, 1.1000), (1.1003, 1.0995, 1.1000), start=C - 900), C + 900)
    assert only(j)["status"] == "OPEN"


def test_dedupe_same_side_open():
    j = TradeJournal()
    assert rec(j, long_tech()) is True
    assert rec(j, long_tech()) is False
    assert rec(j, short_tech()) is True
    j.score("EURUSD", "demo", bars((1.1003, 1.0984, 1.0990)), C + 900)      # the long hits its stop; the short stays open
    assert rec(j, long_tech(), now=C + 900) is True


def test_stats_by_mode_and_taken():
    j = TradeJournal()
    rec(j, long_tech(rr=2.0, tp=1.1030), canon="EURUSD")
    rec(j, long_tech(), canon="GBPUSD", status="SKIPPED")
    rec(j, long_tech(rr=2.0, tp=1.1030), mode="preview")
    win = bars((1.1031, 1.1001, 1.1030))
    j.score("EURUSD", "demo", win, C + 900)
    j.score("GBPUSD", "demo", bars((1.1003, 1.0984, 1.0990)), C + 900)
    j.score("EURUSD", "preview", win, C + 900)
    st = j.stats("demo")
    assert st["overall"] == {"signals": 2, "wins": 1, "losses": 1, "expired": 0, "win_rate": 0.5, "avg_r": 0.5,
                             "total_r": 1.0, "trail_avg_r": st["overall"]["trail_avg_r"],
                             "trail_total_r": st["overall"]["trail_total_r"]}
    assert st["taken"]["total_r"] == 2.0 and st["not_taken"]["total_r"] == -1.0
    assert set(st["by_instrument"]) == {"EURUSD", "GBPUSD"} and st["open"] == 0
    assert j.stats("preview")["overall"]["signals"] == 1
    assert j.stats("live")["overall"] == {"signals": 0, "wins": 0, "losses": 0, "expired": 0, "win_rate": None,
                                          "avg_r": None, "total_r": 0.0, "trail_avg_r": None, "trail_total_r": 0.0}


def test_file_journal_persists(tmp_path):
    p = tmp_path / "journal.sqlite3"
    rec(TradeJournal(p), long_tech())
    assert TradeJournal(p).stats("demo")["open"] == 1


def test_trailing_replay_locks_profit():
    j = TradeJournal()
    rec(j, long_tech(), spread=0.0001, atr=0.0010)
    j.score("EURUSD", "demo", bars((1.1020, 1.0995, 1.1015), (1.1015, 1.1005, 1.1008)), C + 1800)
    r = only(j)
    assert r["status"] == "OPEN"                                            # fixed stop/target not reached
    assert r["trail_status"] == "WIN" and r["trail_r"] == pytest.approx(0.0010 / 0.0015)


def test_trailing_replay_same_as_fixed_when_never_in_profit():
    j = TradeJournal()
    rec(j, long_tech())
    j.score("EURUSD", "demo", bars((1.1002, 1.0990, 1.0992), (1.0995, 1.0980, 1.0982)), C + 1800)
    r = only(j)
    assert (r["status"], r["r"], r["trail_status"], r["trail_r"]) == ("LOSS", -1, "LOSS", -1)


def test_trailing_short_breakeven_uses_spread():
    j = TradeJournal()
    rec(j, short_tech(), spread=0.0001, atr=0.0010)
    # ask low = 1.0994 + 0.0001 = 1.0995: 0.5 ATR in profit -> stop to entry - spread = 1.0999
    j.score("EURUSD", "demo", bars((1.1003, 1.0994, 1.0996), (1.0999, 1.0990, 1.0995)), C + 1800)
    r = only(j)
    assert r["trail_status"] == "WIN" and r["trail_r"] == pytest.approx(0.0001 / 0.0015)
