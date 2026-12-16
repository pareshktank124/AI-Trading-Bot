"""Telegram delivery. Everything is asynchronous so outages never block scanning or alter MT5 outcomes."""
import json
import logging
import queue
import threading
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("aibot.telegram")
START_REPLY = ("✅ Bot started successfully\n"
               "Ai Bot by Ritish Labs will send confirmed MT5 trade fills here.")
RULE = "━━━━━━━━━━━━━━━━━━"
CHAT_NOT_FOUND_HELP = ("Telegram says 'chat not found': the intended user must open the bot in Telegram and tap "
                       "Start, or TELEGRAM_CHAT_ID needs to be corrected.")


def _t(s, n=280):
    return " ".join(str(s or "").split())[:n]


def fmt_price(p, digits):
    return f"{p:.{digits}f}"


def format_entry(f):
    """f: broker_symbol, side, fill_price, sl, tp, digits, confidence, account_label, lots, deal,
    tech_reason, news_reason, risk_reason, partial(bool)."""
    d = f.get("digits", 5)
    head = "⚠️ TRADE PARTIALLY FILLED" if f.get("partial") else "✅ TRADE EXECUTED SUCCESSFULLY"
    lines = [head, RULE, f"🚨 AI Trade Setup: {f['broker_symbol']}",
             f"{f['side']} @ {fmt_price(f['fill_price'], d)}",
             f"🛑 SL: {fmt_price(f['sl'], d)}", f"🎯 TP: {fmt_price(f['tp'], d)}"]
    if f.get("confidence") is not None:
        lines.append(f"🧠 Confidence: {f['confidence']:.0f}% (AI estimate)")
    lines.append(f"📋 {f['account_label']} · {f['lots']} lots · Deal {f['deal']}")
    lines += ["", "💡 Logic:", f"• {_t(f.get('tech_reason'))}"]
    if f.get("news_reason"):
        lines.append(f"• {_t(f['news_reason'])}")
    lines += [f"• {_t(f.get('risk_reason'))}", RULE]
    return "\n".join(lines)[:4096]


def format_close(f):
    d = f.get("digits", 5)
    lines = ["🔒 POSITION CLOSED (confirmed)", RULE, f"{f['broker_symbol']}: closed {f['side']} {f['lots']} lots",
             f"Close price: {fmt_price(f['close_price'], d)}", f"📋 {f['account_label']} · Deal {f['deal']}"]
    if f.get("reason"):
        lines += ["", f"💡 {_t(f['reason'])}"]
    if f.get("reversal"):
        lines.append("↩️ First leg of an approved reversal; the new entry is reported separately if it fills.")
    lines.append(RULE)
    return "\n".join(lines)[:4096]


class TelegramNotifier:
    def __init__(self, token, chat_id, opener=None, redact=()):
        self.token, self.chat_id = token, str(chat_id or "")
        self.enabled = bool(token and chat_id)
        self.opener = opener or urllib.request.urlopen
        self.q = queue.Queue(maxsize=200)
        self.sent, self.failed = 0, 0
        self.last_error = None
        self._stop = threading.Event()
        self._threads = []
        self._offset = None

    # -- helpers
    def _scrub(self, s):
        return str(s).replace(self.token, "<token>") if self.token else str(s)

    def _call(self, method, params, timeout=35):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = urllib.parse.urlencode(params).encode()
        try:
            with self.opener(urllib.request.Request(url, data=data), timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
            except Exception:
                body = {"ok": False, "description": f"HTTP {e.code}"}
            return body
        except Exception as e:
            return {"ok": False, "description": self._scrub(f"{type(e).__name__}")}

    def _deliver(self, chat_id, msg):
        res = self._call("sendMessage", {"chat_id": chat_id, "text": msg})
        if res.get("ok"):
            self.sent += 1
            return True
        self.failed += 1
        desc = str(res.get("description", "unknown error"))
        self.last_error = CHAT_NOT_FOUND_HELP if "chat not found" in desc.lower() else self._scrub(f"Telegram error: {desc}")
        log.warning("%s", self.last_error)
        return False

    # -- public API
    def send(self, msg):
        """Queue a message; never blocks and never raises."""
        if not self.enabled:
            return False
        try:
            self.q.put_nowait(msg)
            return True
        except queue.Full:
            self.failed += 1
            return False

    def handle_update(self, upd):
        m = upd.get("message") or {}
        chat = str((m.get("chat") or {}).get("id", ""))
        txt = str(m.get("text", "")).strip()
        if chat != self.chat_id:
            return False                       # ignore every other chat, silently
        if txt == "/start" or txt.startswith("/start@") or txt.startswith("/start "):
            return self._deliver(chat, START_REPLY)
        return False

    def start(self):
        if not self.enabled:
            return
        for fn in (self._sender, self._poller):
            t = threading.Thread(target=fn, daemon=True, name=fn.__name__)
            t.start()
            self._threads.append(t)

    def stop(self):
        self._stop.set()

    def _sender(self):
        while not self._stop.is_set():
            try:
                msg = self.q.get(timeout=1)
            except queue.Empty:
                continue
            self._deliver(self.chat_id, msg)

    def _poller(self):
        while not self._stop.is_set():
            params = {"timeout": 25, "allowed_updates": json.dumps(["message"])}
            if self._offset is not None:
                params["offset"] = self._offset
            res = self._call("getUpdates", params, timeout=40)
            if not res.get("ok"):
                self.last_error = self._scrub(f"Telegram getUpdates: {res.get('description')}")
                self._stop.wait(10)
                continue
            for upd in res.get("result", []):
                self._offset = upd["update_id"] + 1
                try:
                    self.handle_update(upd)
                except Exception:
                    log.exception("telegram update handling failed")
