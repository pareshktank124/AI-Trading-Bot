"""Local dashboard server: 127.0.0.1 only, JSON control endpoints guarded against cross-origin requests."""
import json
import logging
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config

log = logging.getLogger("aibot.http")
STATIC = Path(__file__).parent / "static"
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/style.css": ("style.css", "text/css; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8")}
MAX_BODY = 4096


class BadRequest(Exception):
    pass


def parse_controls(obj, cfg=config):
    """Validate {interval_minutes?, risk_percent?}. Returns (interval|None, risk|None)."""
    if not isinstance(obj, dict) or not obj or set(obj) - {"interval_minutes", "risk_percent"}:
        raise BadRequest("Body must be an object with interval_minutes and/or risk_percent.")
    iv = rk = None
    if "interval_minutes" in obj:
        v = obj["interval_minutes"]
        if isinstance(v, bool) or not isinstance(v, int) or not cfg.MIN_INTERVAL_MINUTES <= v <= cfg.MAX_INTERVAL_MINUTES:
            raise BadRequest(f"interval_minutes must be a whole number from {cfg.MIN_INTERVAL_MINUTES} to {cfg.MAX_INTERVAL_MINUTES}.")
        iv = v
    if "risk_percent" in obj:
        v = obj["risk_percent"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) \
                or not cfg.MIN_RISK_PERCENT <= v <= cfg.MAX_RISK_PERCENT:
            raise BadRequest(f"risk_percent must be a number from {cfg.MIN_RISK_PERCENT} to {cfg.MAX_RISK_PERCENT}.")
        rk = float(v)
    return iv, rk


def make_handler(engine, sim, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class H(BaseHTTPRequestHandler):
        server_version = "AiBot"

        def log_message(self, fmt, *a):
            log.debug("%s", fmt % a)

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            raw = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
                             "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'")
            self.end_headers()
            self.wfile.write(raw)

        def _host_ok(self):
            return self.headers.get("Host", "") in allowed_hosts      # blocks DNS-rebinding

        def _same_origin(self):
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                return False
            o = self.headers.get("Origin")
            return o is None or o in allowed_origins

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "forbidden host"})
            path = self.path.split("?", 1)[0]
            if path in FILES:
                name, ctype = FILES[path]
                return self._send(200, (STATIC / name).read_bytes(), ctype)
            if path == "/api/state":
                return self._send(200, engine.state())
            if path == "/api/sim/state":
                return self._send(200, sim.state())
            if path == "/api/health":
                return self._send(200, {"ok": True, "mode": engine.s.mode})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok() or not self._same_origin():
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("X-AiBot-Control") != "1" or \
                    not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(400, {"error": "JSON body and X-AiBot-Control: 1 header required"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    raise BadRequest("Body too large.")
                body = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, BadRequest) as e:
                return self._send(400, {"error": str(e) if isinstance(e, BadRequest) else "invalid JSON"})
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/scheduler/start":
                    engine.start_scheduler()
                elif path == "/api/scheduler/pause":
                    engine.pause_scheduler()
                elif path == "/api/scan":
                    if not engine.run_scan_async():
                        return self._send(409, {"error": "A scan is already running."})
                elif path == "/api/settings":
                    engine.set_controls(*parse_controls(body))
                elif path == "/api/sim/run":
                    if not sim.run_async():
                        return self._send(409, {"error": "Simulation is already running."})
                else:
                    return self._send(404, {"error": "not found"})
            except BadRequest as e:
                return self._send(400, {"error": str(e)})
            self._send(200, {"ok": True})

    return H


def serve(engine, sim, port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(engine, sim, port))
    srv.daemon_threads = True
    return srv
