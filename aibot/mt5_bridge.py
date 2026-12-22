"""macOS side of the MT5 bridge: an object that looks like the MetaTrader5 module and forwards each call to
aibot/mt5_bridge_server.py running under MetaTrader 5 for Mac's Wine. See that file for the protocol."""
import json
import socket
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

from .mock_mt5 import MockMT5
from .mt5_bridge_server import ALLOWED, decode as _decode_args

NO_RETRY = frozenset({"order_send", "order_check"})    # never resend something that may have reached the broker
INIT_TIMEOUT = 120         # a first start of the terminal under Wine/Rosetta can be slow


class BridgeError(RuntimeError):
    pass


def _encode(obj):
    if isinstance(obj, datetime):
        return {"__dt__": (obj if obj.tzinfo else obj.replace(tzinfo=timezone.utc)).isoformat()}
    if isinstance(obj, dict):
        return {str(k): _encode(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_encode(v) for v in obj]
    return obj


def _decode(obj):
    if isinstance(obj, list):
        return tuple(_decode(v) for v in obj)
    if isinstance(obj, dict):
        if set(obj) == {"__ns__"}:
            return SimpleNamespace(**{k: _decode(v) for k, v in obj["__ns__"].items()})
        if set(obj) == {"__rows__"}:
            return tuple(dict(r) for r in obj["__rows__"])
        if set(obj) == {"__dt__"}:
            return _decode_args(obj)
        return {k: _decode(v) for k, v in obj.items()}
    return obj


class BridgeMT5:
    def __init__(self, host="127.0.0.1", port=8766, token="", timeout=30, order_timeout=60):
        self._addr, self._token, self._timeout, self._order_timeout = (host, port), token, timeout, order_timeout
        self._sock = self._rf = None
        self._consts = {}
        self._init = None              # (args, kwargs) of initialize(), replayed after every reconnect
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ module-like surface
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name.isupper():
            if name in self._consts:
                return self._consts[name]
            v = getattr(MockMT5, name, None)          # standard MT5 values, used until the bridge answers
            if isinstance(v, int):
                return v
            raise AttributeError(name)
        if name in ALLOWED:
            return lambda *a, **k: self._call(name, a, k)
        raise AttributeError(f"{name} is not available through the MT5 bridge")

    def close(self):
        for f in (self._rf, self._sock):
            try:
                if f is not None:
                    f.close()
            except OSError:
                pass
        self._sock = self._rf = None

    # ------------------------------------------------------------------ transport
    def _timeout_for(self, fn):
        if fn in NO_RETRY:
            return max(self._order_timeout, self._timeout)
        return max(INIT_TIMEOUT, self._timeout) if fn == "initialize" else self._timeout

    def _roundtrip(self, fn, args, kwargs):
        t = self._timeout_for(fn)
        # The bridge refuses to start the call after the deadline, so nothing runs once we have given up.
        line = json.dumps({"token": self._token, "fn": fn, "args": _encode(list(args)), "kwargs": _encode(kwargs),
                           "deadline": time.time() + t})
        self._sock.settimeout(t)
        self._sock.sendall((line + "\n").encode())
        resp = self._rf.readline()
        if not resp:
            raise ConnectionError("bridge closed the connection")
        return json.loads(resp)

    def _connect(self):
        self._sock = socket.create_connection(self._addr, timeout=self._timeout)
        self._rf = self._sock.makefile("rb")
        msg = self._roundtrip("__constants__", (), {})
        self._check(msg)
        self._consts = dict(msg["result"])
        if self._init is not None:     # a restarted bridge has a fresh, uninitialized MetaTrader5 module
            self._roundtrip("initialize", *self._init)

    def _check(self, msg):
        if msg.get("ok"):
            return
        err = str(msg.get("error", "unknown bridge error"))
        if "token" in err:
            self.close()
            raise BridgeError("MT5 bridge refused the token; MT5_BRIDGE_TOKEN in .env must match the bridge.")
        raise BridgeError(f"MT5 call failed through the bridge: {err}")

    def _call(self, fn, args, kwargs):
        with self._lock:
            attempts = 1 if fn in NO_RETRY else 2
            for i in range(attempts):
                try:
                    if self._sock is None:
                        self._connect()
                    if fn == "initialize":
                        self._init = (args, kwargs)
                    msg = self._roundtrip(fn, args, kwargs)
                    break
                except BridgeError:
                    raise
                except socket.timeout:
                    # The call may still be running on the bridge; a retry would only queue a second copy.
                    self.close()
                    raise BridgeError(f"MT5 bridge timed out on {fn}; is MetaTrader 5 responding?") from None
                except (OSError, ValueError) as e:            # ConnectionError and socket.timeout are OSErrors
                    self.close()
                    if i == attempts - 1:
                        raise BridgeError(f"MT5 bridge unavailable ({type(e).__name__}); is run.sh running the "
                                          f"bridge and is MetaTrader 5 open?") from None
            self._check(msg)
            return _decode(msg["result"])
