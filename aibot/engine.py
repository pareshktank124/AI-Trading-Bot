"""Scan pipeline, scheduler, and the state shown on the Real dashboard."""
import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone

from . import agents, config, market
from .agents import AIError

log = logging.getLogger("aibot.engine")
STAGES = [("news", "News Analyst"), ("technical", "Technical Analyst"),
          ("risk", "Risk Manager"), ("execution", "MT5 Execution")]


def iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")


class PreviewNews:
    def collect(self, now=None):
        t = iso()
        return {"sources": [{"name": "preview", "ok": True, "fetched_at": t, "error": None, "count": 0}],
                "all_failed": False, "calendar": [], "calendar_fetched_at": time.time(),
                "yields": {}, "headlines": []}


def status_text(i):
    if not i["eligibility"]["ok"]:
        return "Skipped: " + i["eligibility"]["reason"]
    if i.get("blocked"):
        return "Blocked: " + i["blocked"]
    ex = i.get("execution") or {}
    if ex.get("status") and ex["status"] != "NO_ORDER":
        return f"{ex['status']}: {ex.get('detail', '')}".strip()
    d = i.get("decision")
    if d:
        return f"{d['action']}: {d['reason']}"
    t = i.get("technical") or {}
    if t.get("setup") in ("WAIT", "REJECTED", "INVALID", "MISSING"):
        return f"{t['setup']}: {t.get('reject_reason') or t.get('reason', '')}"
    return "Pending"


class Engine:
    def __init__(self, settings, mt5, data, executor, ai, news, notifier=None, clock=time.time, audit_path=None,
                 guard=None, journal=None, trailing=None):
        self.s, self.mt5, self.data, self.exe, self.ai, self.news = settings, mt5, data, executor, ai, news
        self.notifier, self.clock, self.audit_path = notifier, clock, audit_path
        self.guard, self.journal, self.trailing = guard, journal, trailing
        self.trailing_status = None
        self._trail_warned = {}          # ticket -> ts of the last "not moved" note
        self.risk_status = None
        self.journal_stats = None
        self.lock = threading.RLock()
        self.interval = config.SCAN_INTERVAL_MINUTES
        self.risk = config.RISK_PERCENT
        self.running = False
        self.scanning = False
        self.stage = None
        self.next_run_ts = None
        self.last_started = None
        self.last_scan_at = None
        self.pause_gen = 0
        self.cycle = None
        self.cycle_no = 0
        self.pipeline = self._blank_pipeline()
        self.logbuf = deque(maxlen=200)
        self.account = {"available": False, "reason": "Waiting for first MT5 account refresh."}
        self.connection = {"status": "starting", "detail": ""}
        self._stop = threading.Event()
        self._threads = []

    # ------------------------------------------------------------------ logging
    def note(self, msg, level="info"):
        for sec in self.s.secrets:
            msg = msg.replace(sec, "<hidden>")
        with self.lock:
            self.logbuf.append({"t": iso(self.clock()), "level": level, "msg": msg})
        getattr(log, "warning" if level == "warn" else "info")(msg)

    def _blank_pipeline(self):
        return [{"key": k, "name": n, "status": "idle", "summary": ""} for k, n in STAGES]

    def _stage(self, key, status, summary=""):
        with self.lock:
            for p in self.pipeline:
                if p["key"] == key:
                    p["status"], p["summary"] = status, summary
            self.stage = key if status == "active" else self.stage

    # ------------------------------------------------------------------ controls
    def start_scheduler(self):
        with self.lock:
            self.running = True
            self.next_run_ts = self.clock()
        self.note("Scheduler started.")

    def pause_scheduler(self):
        with self.lock:
            self.running = False
            self.next_run_ts = None
            self.pause_gen += 1
        self.note("Scheduler paused. Orders not yet sent by an in-flight cycle are blocked.", "warn")

    def set_controls(self, interval=None, risk=None):
        with self.lock:
            if interval is not None:
                self.interval = interval
                if self.running and self.last_started:
                    self.next_run_ts = max(self.last_started + interval * 60, self.clock())
            if risk is not None:
                self.risk = risk
        self.note(f"Controls updated: interval={self.interval} min, risk={self.risk}% (applies to the next scan).")

    def _begin(self):
        with self.lock:
            if self.scanning:
                return False
            self.scanning = True
            return True

    def run_scan_async(self):
        if not self._begin():
            return False
        threading.Thread(target=self._run_guarded, args=("manual",), daemon=True, name="manual-scan").start()
        return True

    def run_scan_blocking(self, trigger="manual"):
        if not self._begin():
            return False
        self._run_guarded(trigger)
        return True

    def _run_guarded(self, trigger):
        try:
            self._cycle(trigger)
        except Exception as e:
            log.exception("scan crashed")
            self.note(f"Scan crashed: {type(e).__name__}: {e}", "warn")
            self._stage(self.stage or "news", "failed", f"Unexpected error: {type(e).__name__}")
        finally:
            with self.lock:
                self.scanning = False
                self.stage = None
                self.last_scan_at = iso(self.clock())

    # ------------------------------------------------------------------ the cycle
    def _cycle(self, trigger):
        t0 = self.clock()
        with self.lock:
            self.cycle_no += 1
            risk, gen, cid = self.risk, self.pause_gen, self.cycle_no   # one risk setting per cycle
            self.last_started = t0
            self.pipeline = self._blank_pipeline()
        gate = lambda: "Scheduler was paused; no new orders are sent for this cycle." if self.pause_gen != gen else None
        cyc = {"id": cid, "trigger": trigger, "started_at": iso(t0), "finished_at": None, "risk_percent": risk,
               "ai_calls": 0, "news_sources": [], "news_failed": False, "mode": self.s.mode,
               "instruments": [self._blank(n) for n in config.INSTRUMENTS]}
        with self.lock:
            self.cycle = cyc
        by = {i["canonical"]: i for i in cyc["instruments"]}
        self.note(f"Scan #{cid} started ({trigger}), risk {risk}%.")

        # 1. Eligibility: before any news or AI call
        self._stage("news", "active", "Checking which instruments are eligible…")
        snaps = {}
        try:
            self.data.calibrate_clock(self.clock())
        except Exception as e:
            self.note(f"Server-time calibration failed: {e}", "warn")
        for n in config.INSTRUMENTS:
            try:
                snap = self.data.snapshot(n, datetime.fromtimestamp(self.clock(), timezone.utc))
            except Exception as e:
                snap = {"canonical": n, "eligible": False, "reason": f"MT5 error: {type(e).__name__}",
                        "broker_symbol": None, "bid": None, "ask": None}
            inst = by[n]
            inst.update(broker_symbol=snap["broker_symbol"], bid=snap["bid"], ask=snap["ask"])
            inst["eligibility"] = {"ok": snap["eligible"], "reason": snap["reason"]}
            if snap["eligible"]:
                snaps[n] = snap
                a = snap["analysis"]
                off = self.data.clock.offset
                inst.update(indicators=a["indicators"], levels={"support": a["levels"]["support"],
                            "resistance": a["levels"]["resistance"]}, rsi=a["indicators"]["rsi14"],
                            rsi_series=a["rsi_series"],
                            candles=[{"t": c["time"] - off, "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"]}
                                     for c in snap["m15"][-50:]])
        names = list(snaps)
        if self.journal is not None:
            off, now = self.data.clock.offset, self.clock()
            for n in names:
                self._journal(lambda n=n: self.journal.score(
                    n, self.s.mode, [dict(c, time=c["time"] - off) for c in snaps[n]["m15"]], now))
        if not names:
            self._stage("news", "skipped", "No eligible instruments; no news or AI calls made.")
            for k in ("technical", "risk", "execution"):
                self._stage(k, "skipped", "Nothing to analyse.")
            return self._finish(cyc, t0, "No instruments eligible; zero AI calls.")

        # 2. News analyst
        self._stage("news", "active", f"Collecting news for {len(names)} instruments…")
        try:
            bundle = self.news.collect()
        except Exception as e:
            bundle = {"sources": [], "all_failed": True, "calendar": [], "yields": {}, "headlines": []}
            self.note(f"News collection error: {type(e).__name__}", "warn")
        cyc["news_sources"] = bundle["sources"]
        if bundle["all_failed"]:
            cyc["news_failed"] = True
            self._stage("news", "failed", "All news providers are unavailable; the cycle could not complete its news stage.")
            for n in names:
                by[n]["news"] = {"status": "unavailable", "bias": "UNAVAILABLE", "reason": "All news providers failed this cycle."}
                by[n]["technical"] = {"setup": "NOT_RUN", "reason": "Cycle stopped at the news stage."}
            for k in ("technical", "risk", "execution"):
                self._stage(k, "skipped", "Stopped: news stage could not complete.")
            return self._finish(cyc, t0, "News stage could not complete; no AI calls made.")
        if self.guard is not None:
            now = self.clock()
            self.guard.update_calendar(bundle["calendar"], bundle.get("calendar_fetched_at"))
            for n in list(names):
                if self.exe.bot_positions(snaps[n]["broker_symbol"]):
                    continue              # an open bot position is always reviewed (it may need closing)
                why = self.guard.entry_block(n, now)
                if why:
                    by[n]["blocked"] = why
                    names.remove(n)
            if not names:
                self._stage("news", "skipped", "All eligible instruments blocked by risk limits; no AI calls made.")
                for k in ("technical", "risk", "execution"):
                    self._stage(k, "skipped", "Blocked by risk limits.")
                return self._finish(cyc, t0, "All eligible instruments blocked by risk limits; zero AI calls.")
        news = self._ai_stage(cyc, "news", agents.NEWS_SYSTEM,
                              {"instruments": names, "calendar": bundle["calendar"], "yields": bundle["yields"],
                               "headlines": [h["title"] for h in bundle["headlines"]][:40]},
                              lambda r: agents.validate_news(r, names),
                              lambda why: agents.all_unavailable(names, why))
        for n in names:
            by[n]["news"] = news[n]
        bad = sum(1 for v in news.values() if v["status"] != "ok")
        self._stage("news", "done" if not bad else "failed",
                    f"{len(names) - bad}/{len(names)} instruments assessed" + (f"; {bad} unavailable" if bad else ""))

        # 3. Technical analyst
        self._stage("technical", "active", "Analysing charts…")
        off = self.data.clock.offset
        payload = {"instruments": {n: {
            "bid": snaps[n]["bid"], "ask": snaps[n]["ask"], "news_bias": news[n]["bias"], "news_reason": news[n]["reason"],
            "indicators": snaps[n]["analysis"]["indicators"],
            "support": snaps[n]["analysis"]["levels"]["support"], "resistance": snaps[n]["analysis"]["levels"]["resistance"],
            "major_levels": snaps[n]["analysis"]["levels"]["levels"],
            "m15_candles": [{"t": iso(c["time"] - off), "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"], "v": c["volume"]}
                            for c in snaps[n]["m15"][-config.M15_SEND:]],
            "daily_candles": [{"t": iso(c["time"] - off), "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"], "v": c["volume"]}
                              for c in snaps[n]["d1"][-config.D1_SEND:]]} for n in names}}
        quotes = {n: (snaps[n]["bid"], snaps[n]["ask"]) for n in names}
        atrs = {n: snaps[n]["analysis"]["indicators"]["atr14"] for n in names}
        tech = self._ai_stage(cyc, "technical", agents.TECH_SYSTEM, payload,
                              lambda r: agents.validate_technical(r, names, quotes, atrs),
                              lambda why: {n: {"setup": "MISSING", "reason": why} for n in names})
        cands = {}
        for n in names:
            by[n]["technical"] = tech[n]
            if tech[n]["setup"] in ("LONG", "SHORT"):
                cands[n] = dict(tech[n], atr=atrs[n])
        self._stage("technical", "done", f"{len(cands)} valid setups, "
                    f"{sum(1 for v in tech.values() if v['setup'] == 'WAIT')} WAIT, "
                    f"{sum(1 for v in tech.values() if v['setup'] in ('REJECTED', 'INVALID', 'MISSING'))} rejected/missing")

        # 4. Risk manager: only when a valid setup exists
        if not cands:
            self._stage("risk", "skipped", "No valid LONG/SHORT setup; no AI call made.")
            self._stage("execution", "skipped", "No orders to send.")
            self._record(cid, names, tech, snaps, atrs, by)
            return self._finish(cyc, t0, "No valid setups.")
        self._stage("risk", "active", f"Reviewing {len(cands)} candidates…")
        positions, expected = {}, {}
        for n in cands:
            ps = self.exe.bot_positions(snaps[n]["broker_symbol"])
            positions[n] = ps
            expected[n] = [p["ticket"] for p in ps]
        rpay = {"risk_per_trade_percent": risk,
                "candidates": {n: {k: c[k] for k in ("setup", "entry", "sl", "tp", "rr", "reason")} for n, c in cands.items()},
                "news": {n: {"bias": news[n]["bias"], "reason": news[n]["reason"]} for n in cands},
                "positions": positions}
        decisions = self._ai_stage(cyc, "risk", agents.RISK_SYSTEM, rpay,
                                   lambda r: agents.validate_decisions(r, cands, positions),
                                   lambda why: {n: {"action": "NONE", "reason": why} for n in cands})
        for n in cands:
            by[n]["decision"] = decisions[n]
        self._stage("risk", "done", ", ".join(f"{n}:{d['action']}" for n, d in decisions.items()))

        # 5. Deterministic execution
        self._stage("execution", "active", "Validating and submitting…")
        for n, c in cands.items():
            sym = snaps[n]["broker_symbol"]
            ctx = {"confidence": c.get("confidence"), "tech_reason": c["reason"],
                   "news_reason": news[n]["reason"] if news[n]["status"] == "ok" else None,
                   "risk_reason": decisions[n]["reason"]}
            try:
                res = self.exe.execute(n, sym, c, decisions[n], expected[n], risk, gate, ctx)
            except Exception as e:
                log.exception("execution error")
                res = {"status": "UNKNOWN", "detail": f"Unexpected execution error ({type(e).__name__}); verify in MT5."}
            by[n]["execution"] = res
            self.note(f"{n}: {res['status']} - {res.get('detail', '')}")
        st = [by[n]["execution"]["status"] for n in cands]
        self._stage("execution", "failed" if any(s in ("REJECTED", "UNKNOWN", "BLOCKED", "REVERSE_FAILED", "CLOSE_FAILED") for s in st) else "done",
                    ", ".join(f"{n}:{by[n]['execution']['status']}" for n in cands))
        self._record(cid, names, tech, snaps, atrs, by)
        return self._finish(cyc, t0, "Scan complete.")

    # ------------------------------------------------------------------ journal
    def _journal(self, fn):
        try:
            return fn()
        except Exception as e:
            log.exception("journal error")
            self.note(f"Journal error: {type(e).__name__}", "warn")

    def _record(self, cid, names, tech, snaps, atrs, by):
        if self.journal is None:
            return
        now = self.clock()
        for n in names:
            if tech[n]["setup"] in ("LONG", "SHORT"):
                self._journal(lambda n=n: self.journal.record(
                    cid, self.s.mode, n, snaps[n]["broker_symbol"], tech[n], snaps[n]["bid"], snaps[n]["ask"],
                    atrs[n], by[n].get("decision"), by[n].get("execution"), now))

    def _ai_stage(self, cyc, stage, system, payload, validate, fallback):
        cyc["ai_calls"] += 1
        try:
            raw = self.ai.chat_json(stage, system, payload)
        except AIError as e:
            self.note(f"{stage}: {e}", "warn")
            return fallback(str(e))
        except Exception as e:
            self.note(f"{stage}: unexpected AI error {type(e).__name__}", "warn")
            return fallback(f"Unexpected AI error ({type(e).__name__}).")
        return validate(raw)

    def _blank(self, n):
        return {"canonical": n, "broker_symbol": None, "bid": None, "ask": None,
                "eligibility": {"ok": False, "reason": "Not scanned yet."}, "news": None, "technical": None,
                "decision": None, "execution": None}

    def _finish(self, cyc, t0, summary):
        if self.journal is not None:
            st = self._journal(lambda: self.journal.stats(self.s.mode))
            if st is not None:
                with self.lock:
                    self.journal_stats = st
        cyc["finished_at"] = iso(self.clock())
        cyc["summary"] = summary
        for i in cyc["instruments"]:
            i["status_text"] = status_text(i)
        self.note(f"Scan #{cyc['id']} finished: {summary} ({cyc['ai_calls']} AI calls).")
        self._audit(cyc)

    def _audit(self, cyc):
        if not self.audit_path:
            return
        rec = {k: v for k, v in cyc.items() if k != "instruments"}
        rec["instruments"] = [{k: v for k, v in i.items() if k not in ("candles", "rsi_series", "indicators", "levels")}
                              for i in cyc["instruments"]]
        line = json.dumps(rec, separators=(",", ":"), default=str)
        for sec in self.s.secrets:
            line = line.replace(sec, "<hidden>")
        try:
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            log.warning("audit write failed: %s", e)

    # ------------------------------------------------------------------ background threads
    def start_threads(self):
        for fn in (self._scheduler_loop, self._account_loop):
            t = threading.Thread(target=fn, daemon=True, name=fn.__name__)
            t.start()
            self._threads.append(t)

    def stop(self):
        self._stop.set()

    def _scheduler_loop(self):
        while not self._stop.is_set():
            with self.lock:
                due = self.running and self.next_run_ts is not None and self.clock() >= self.next_run_ts
            if due:
                started = self.clock()
                if self._begin():
                    self._run_guarded("scheduler")
                with self.lock:
                    if self.running:
                        self.next_run_ts = max(started + self.interval * 60, self.clock())
            self._stop.wait(0.5)

    def refresh_account(self):
        try:
            snap = self.exe.account_snapshot()
            if self.guard is not None:
                try:
                    self.guard.update_account()
                    rs = self.guard.status()
                except Exception as e:
                    rs = {"error": f"Risk status unavailable ({type(e).__name__})."}
                with self.lock:
                    self.risk_status = rs
            ok, why = self.exe.account_check() if self.s.mode != "observe" else (True, None)
            if self.trailing is not None and ok and snap["available"] and not self.exe.halted:
                self._run_trailing()           # only on the verified account, never after an account switch
            with self.lock:
                self.account = snap
                if not snap["available"]:
                    self.connection = {"status": "disconnected", "detail": snap["reason"]}
                else:
                    self.connection = {"status": "connected" if self.s.mode != "preview" else "preview",
                                       "detail": why or "", "account_type": snap["account_type"],
                                       "account_ref": snap["account_ref"], "execution_ok": ok}
        except Exception as e:
            with self.lock:
                self.account = {"available": False, "reason": f"MT5 account read failed ({type(e).__name__})."}
                self.connection = {"status": "disconnected", "detail": self.account["reason"]}

    def _run_trailing(self):
        try:
            results = self.trailing.tick()
            ts = self.trailing.status()
        except Exception as e:
            log.exception("trailing stop error")
            results, ts = [], None
            self.note(f"Trailing stop check failed ({type(e).__name__}).", "warn")
        now = self.clock()
        for r in results:
            if r["ok"]:
                self.note(f"Trailing stop on {r['symbol']} #{r['ticket']} moved {r['old_sl']} -> {r['new_sl']}.")
                self._trail_warned.pop(r["ticket"], None)
            elif now - self._trail_warned.get(r["ticket"], -1e18) >= 60:
                self._trail_warned[r["ticket"]] = now
                self.note(f"Trailing stop not moved on {r['symbol']}: {r['detail']}", "warn")
        with self.lock:
            self.trailing_status = ts

    def _account_loop(self):
        while not self._stop.is_set():
            self.refresh_account()
            self._stop.wait(config.ACCOUNT_REFRESH_SECONDS)

    # ------------------------------------------------------------------ state for the dashboard
    def state(self):
        with self.lock:
            cyc = self.cycle
            acct = dict(self.account)
            positions = acct.pop("positions", [])
            return {
                "view": "real", "mode": self.s.mode, "now": iso(self.clock()),
                "connection": dict(self.connection), "warnings": list(self.s.warnings),
                "telegram": {"configured": bool(self.notifier and self.notifier.enabled),
                             "last_error": getattr(self.notifier, "last_error", None)},
                "execution_halted": self.exe.halted,
                "account": acct, "positions": positions,
                "scheduler": {"running": self.running, "scanning": self.scanning, "stage": self.stage,
                              "next_run_at": iso(self.next_run_ts) if self.next_run_ts else None,
                              "last_scan_at": self.last_scan_at, "interval_minutes": self.interval,
                              "risk_percent": self.risk, "min_interval": config.MIN_INTERVAL_MINUTES,
                              "max_interval": config.MAX_INTERVAL_MINUTES, "min_risk": config.MIN_RISK_PERCENT,
                              "max_risk": config.MAX_RISK_PERCENT},
                "pipeline": [dict(p) for p in self.pipeline],
                "instruments": json.loads(json.dumps(cyc["instruments"], default=str)) if cyc else
                               [self._with_text(self._blank(n)) for n in config.INSTRUMENTS],
                "cycle": {k: v for k, v in cyc.items() if k != "instruments"} if cyc else None,
                "log": list(self.logbuf)[-100:],
                "risk": self.risk_status,
                "trailing": self.trailing_status,
                "journal": self.journal_stats,
            }

    def _with_text(self, i):
        i["status_text"] = "Not scanned yet."
        return i
