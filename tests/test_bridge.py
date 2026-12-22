import json
import socket
import threading
from datetime import datetime, timedelta, timezone

import pytest

from aibot import mt5_bridge_server as srvmod
from aibot.market_data import to_candles
from aibot.mock_mt5 import MockMT5
from aibot.mt5_bridge import BridgeError, BridgeMT5
from conftest import Clock

TOKEN = "tok-123"


@pytest.fixture
def bridge():
    clock = Clock()
    mock = MockMT5(now_fn=clock)
    server = srvmod.serve(mock, TOKEN, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    client = BridgeMT5("127.0.0.1", port, TOKEN, timeout=5)
    yield client, mock, port, server, clock
    client.close()
    server.shutdown()
    server.server_close()


def raw(port, line, read_tail=True):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        s.sendall(line if isinstance(line, bytes) else line.encode())
    except OSError:
        pass                                 # server may hang up mid-send on an oversized line
    data = b""
    try:
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        tail = s.recv(10) if read_tail else None     # connection closed afterwards?
    except OSError:
        tail = b""
    s.close()
    return data, tail


def test_constants_and_objects_round_trip(bridge):
    c, mock, *_ = bridge
    assert c.ORDER_TYPE_BUY == 0 and c.TRADE_ACTION_SLTP == 6 and c.TIMEFRAME_M15 == 15
    assert c.account_info().balance == 10000 and c.account_info().login == mock.login
    assert c.symbol_info("EURUSDm").digits == 5
    assert isinstance(c.positions_get(), tuple)
    assert c.initialize() is True


def test_rates_round_trip(bridge):
    c, *_ = bridge
    rates = c.copy_rates_from_pos("EURUSDm", c.TIMEFRAME_M15, 1, 300)
    assert len(rates) == 300 and set(rates[0]) >= {"time", "open", "high", "low", "close", "tick_volume"}
    assert len(to_candles(rates)) == 300


def test_order_send_dict_and_datetime_args(bridge):
    c, mock, *_ = bridge
    tick = c.symbol_info_tick("EURUSDm")
    res = c.order_send({"action": c.TRADE_ACTION_DEAL, "symbol": "EURUSDm", "volume": 0.1, "type": c.ORDER_TYPE_BUY,
                        "price": tick.ask, "sl": tick.ask - 0.01, "tp": tick.ask + 0.02, "magic": 7})
    assert res.retcode == 10009 and len(c.positions_get(symbol="EURUSDm")) == 1
    now = datetime.now(timezone.utc)
    assert isinstance(c.history_deals_get(now - timedelta(days=1), now), tuple)


def test_none_result_and_server_error(bridge):
    c, mock, *_ = bridge
    assert c.symbol_info("NOPE") is None
    def boom():
        raise ValueError("kaput")
    mock.account_info = boom
    with pytest.raises(BridgeError, match="ValueError"):
        c.account_info()


def test_wrong_token_and_non_allowlisted_refused(bridge):
    c, mock, port, *_ = bridge
    bad = BridgeMT5("127.0.0.1", port, "wrong", timeout=5)
    with pytest.raises(BridgeError, match="token"):
        bad.account_info()
    with pytest.raises(AttributeError):
        c.order_delete
    with pytest.raises(AttributeError):
        getattr(c, "eval")
    data, _ = raw(port, json.dumps({"token": TOKEN, "fn": "__import__", "args": ["os"], "kwargs": {}}) + "\n", read_tail=False)
    assert json.loads(data)["ok"] is False


def test_binds_loopback_only(bridge):
    *_, server, _clock = bridge
    assert server.server_address[0] == "127.0.0.1"


def test_unreachable_bridge_raises_cleanly():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    c = BridgeMT5("127.0.0.1", port, TOKEN, timeout=2)
    with pytest.raises(BridgeError):
        c.account_info()
    assert c.ORDER_TYPE_SELL == 1 and c.TRADE_RETCODE_DONE == 10009


def test_reconnects_once_for_reads_never_for_order_send(bridge):
    c, mock, *_ = bridge
    c.account_info()
    c._sock.shutdown(socket.SHUT_RDWR)            # connection dropped (e.g. the bridge restarted)
    assert c.account_info().balance == 10000
    c._sock.shutdown(socket.SHUT_RDWR)
    with pytest.raises(BridgeError):
        c.order_send({"action": 1, "symbol": "EURUSDm", "volume": 0.1, "type": 0, "price": 1.0})
    assert mock.positions == []


def test_concurrent_calls_do_not_interleave(bridge):
    c, *_ = bridge
    syms = ["EURUSDm", "GBPUSDm", "USDJPYm", "AUDUSDm", "NZDUSDm", "USDCADm", "USDCHFm", "XAUUSDm"]
    bad = []
    def work(sym):
        for _ in range(20):
            if c.symbol_info(sym).name != sym:
                bad.append(sym)
    ts = [threading.Thread(target=work, args=(s,)) for s in syms]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert bad == []


def test_bad_requests_refused_server_survives(bridge):
    c, mock, port, *_ = bridge
    data, tail = raw(port, "not json\n")
    assert json.loads(data)["ok"] is False and tail == b""
    data, tail = raw(port, b"x" * (5 * 1024 * 1024) + b"\n")
    assert tail == b""
    assert c.account_info().balance == 10000


# ---------------------------------------------------------------- the bot over the bridge
from conftest import FakeAI, long_for, make, by


def test_full_cycle_through_bridge(bridge):
    c, mock, port, server, clock = bridge
    eng, _, ai, *_ = make(mt5=c, clock=clock, ai=FakeAI(tech=long_for(["EURUSD"])))
    assert eng.run_scan_blocking("test")
    assert by(eng)["EURUSD"]["execution"]["status"] == "FILLED"
    p = mock.positions[0]
    mock.quote_override[p.symbol] = (round(p.price_open + 0.0100, 5), round(p.price_open + 0.0101, 5))
    eng.refresh_account()
    assert p.sl > p.price_open and eng.state()["trailing"][0]["locked"] is True


def test_engine_survives_bridge_down():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    dead = BridgeMT5("127.0.0.1", port, TOKEN, timeout=2)
    eng, _, ai, *_ = make(mt5=dead)
    eng.refresh_account()
    assert eng.state()["connection"]["status"] == "disconnected"
    assert eng.run_scan_blocking("test") and ai.total == 0


def test_build_mt5_requires_token():
    from aibot import app
    from aibot.settings import Settings
    with pytest.raises(SystemExit, match="MT5_BRIDGE_TOKEN"):
        app.build_mt5(Settings(mode="demo", mt5_bridge=True))


class InitGated(MockMT5):
    """Like the real MetaTrader5 module: nothing answers until initialize() ran in this process."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.ready, self.init_calls = False, []

    def initialize(self, *a, **k):
        self.ready = True
        self.init_calls.append(k)
        return True

    def account_info(self):
        return super().account_info() if self.ready else None


def _serve(obj, port=0):
    server = srvmod.serve(obj, TOKEN, port=port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_restarted_bridge_gets_initialize_replayed():
    first = InitGated(now_fn=Clock())
    s1 = _serve(first)
    port = s1.server_address[1]
    c = BridgeMT5("127.0.0.1", port, TOKEN, timeout=5)
    assert c.initialize(path=r"C:\Program Files\MetaTrader 5\terminal64.exe") is True
    assert c.account_info().balance == 10000
    c._sock.shutdown(socket.SHUT_RDWR)            # the bridge process died ...
    s1.shutdown(); s1.server_close()
    second = InitGated(now_fn=Clock())            # ... and run.sh/launchd started a fresh one
    s2 = _serve(second, port)
    try:
        assert c.account_info().balance == 10000
        assert second.init_calls == [{"path": r"C:\Program Files\MetaTrader 5\terminal64.exe"}]
    finally:
        c.close(); s2.shutdown(); s2.server_close()


class Slow(MockMT5):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.account_calls = self.orders_run = 0

    def account_info(self):
        self.account_calls += 1
        import time; time.sleep(1.5)
        return super().account_info()

    def order_send(self, req):
        self.orders_run += 1
        return super().order_send(req)


def test_timed_out_requests_are_not_retried_or_run_late():
    import time
    mock = Slow(now_fn=Clock())
    server = _serve(mock)
    c = BridgeMT5("127.0.0.1", server.server_address[1], TOKEN, timeout=0.4, order_timeout=0.6)
    try:
        with pytest.raises(BridgeError, match="timed out"):
            c.account_info()                       # slow read: give up, do not queue a second copy
        with pytest.raises(BridgeError):
            c.order_send({"action": 1, "symbol": "EURUSDm", "volume": 0.1, "type": 0, "price": 1.0})
        time.sleep(2.5)                            # the stale read finishes on the bridge ...
        assert mock.account_calls == 1
        assert mock.orders_run == 0 and mock.positions == []   # ... and the abandoned order never runs
    finally:
        c.close(); server.shutdown(); server.server_close()


def test_order_and_initialize_calls_get_longer_timeouts():
    c = BridgeMT5("127.0.0.1", 1, TOKEN, timeout=30)
    assert c._timeout_for("account_info") == 30
    assert c._timeout_for("order_send") >= 60 and c._timeout_for("order_check") >= 60
    assert c._timeout_for("initialize") >= 120
