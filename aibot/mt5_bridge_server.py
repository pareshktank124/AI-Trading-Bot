"""MT5 bridge server. Runs under the Windows Python inside MetaTrader 5 for Mac's Wine prefix and exposes an
allow-listed set of MetaTrader5 functions to the macOS bot over 127.0.0.1.

Protocol: one JSON object per line. Request {"token", "fn", "args", "kwargs"}; response {"ok": true, "result": ...}
or {"ok": false, "error": "..."}. A wrong token or a malformed / oversized line closes the connection.

Standalone on purpose: it imports nothing from the aibot package (it runs under a different Python).
Usage (under Wine):  python.exe mt5_bridge_server.py [--port 8766]   with MT5_BRIDGE_TOKEN in the environment.
"""
import argparse
import hmac
import json
import os
import socketserver
import sys
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

ALLOWED = frozenset({
    "initialize", "shutdown", "last_error", "version", "terminal_info", "account_info", "symbol_info",
    "symbol_info_tick", "symbol_select", "copy_rates_from_pos", "positions_get", "orders_get", "history_deals_get",
    "order_calc_profit", "order_check", "order_send",
})
MAX_LINE = 4 * 1024 * 1024


def encode(obj):
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, datetime):
        return {"__dt__": obj.isoformat()}
    if hasattr(obj, "_asdict"):                                   # MetaTrader5 namedtuples
        return {"__ns__": {k: encode(v) for k, v in obj._asdict().items()}}
    if isinstance(obj, SimpleNamespace):
        return {"__ns__": {k: encode(v) for k, v in vars(obj).items()}}
    names = getattr(getattr(obj, "dtype", None), "names", None)
    if names:                                                     # numpy structured array (rates)
        return {"__rows__": [{n: encode(row[n]) for n in names} for row in obj]}
    if hasattr(obj, "item") and not isinstance(obj, (list, tuple, dict)):
        return encode(obj.item())                                 # numpy scalar
    if isinstance(obj, dict):
        return {str(k): encode(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [encode(v) for v in obj]
    return str(obj)


def decode(obj):
    if isinstance(obj, list):
        return [decode(v) for v in obj]
    if isinstance(obj, dict):
        if set(obj) == {"__dt__"}:
            d = datetime.fromisoformat(obj["__dt__"])
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return {k: decode(v) for k, v in obj.items()}
    return obj


def constants(mt5):
    out = {}
    for k in dir(mt5):
        if k.isupper():
            v = getattr(mt5, k, None)
            if isinstance(v, int) and not isinstance(v, bool):
                out[k] = v
    return out


def serve(mt5, token, host="127.0.0.1", port=8766):
    if not token:
        raise ValueError("a bridge token is required")
    lock = threading.Lock()
    secret = token.encode()

    class Handler(socketserver.StreamRequestHandler):
        def reply(self, msg):
            self.wfile.write((json.dumps(msg) + "\n").encode())
            self.wfile.flush()

        def handle(self):
            while True:
                line = self.rfile.readline(MAX_LINE + 1)
                if not line:
                    return
                if len(line) > MAX_LINE:
                    return                                        # oversized: hang up
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict):
                        raise ValueError("request must be an object")
                except ValueError:
                    self.reply({"ok": False, "error": "malformed request"})
                    return
                if not hmac.compare_digest(str(req.get("token", "")).encode(), secret):
                    self.reply({"ok": False, "error": "bad bridge token"})
                    return
                fn = req.get("fn")
                try:
                    if fn == "__constants__":
                        result = constants(mt5)
                    elif fn in ALLOWED:
                        args, kwargs = decode(req.get("args") or []), decode(req.get("kwargs") or {})
                        deadline = req.get("deadline")
                        wait = -1 if deadline is None else max(0.0, float(deadline) - time.time())
                        if not lock.acquire(timeout=wait):
                            self.reply({"ok": False, "error": f"not executed: {fn} expired waiting for MT5"})
                            continue
                        try:
                            if deadline is not None and time.time() >= float(deadline):
                                self.reply({"ok": False, "error": f"not executed: {fn} expired waiting for MT5"})
                                continue
                            result = getattr(mt5, fn)(*args, **kwargs)
                        finally:
                            lock.release()
                    else:
                        self.reply({"ok": False, "error": f"function not allowed: {fn!r}"})
                        continue
                    self.reply({"ok": True, "result": encode(result)})
                except Exception as e:
                    self.reply({"ok": False, "error": f"{type(e).__name__}: {e}"})

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server((host, port), Handler)


def main(argv=None):
    ap = argparse.ArgumentParser(description="MetaTrader5 bridge for the Ai Bot on macOS")
    ap.add_argument("--port", type=int, default=int(os.environ.get("MT5_BRIDGE_PORT") or 8766))
    a = ap.parse_args(argv)
    token = os.environ.get("MT5_BRIDGE_TOKEN", "").strip()
    if not token:
        print("MT5_BRIDGE_TOKEN is not set.", file=sys.stderr)
        return 2
    import MetaTrader5 as mt5
    server = serve(mt5, token, "127.0.0.1", a.port)
    print(f"MT5 bridge listening on 127.0.0.1:{a.port} (MetaTrader5 {getattr(mt5, '__version__', '?')})", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
