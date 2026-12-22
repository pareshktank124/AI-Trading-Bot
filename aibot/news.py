"""News providers. Each provider is cached and fails independently. All content is untrusted data."""
import csv
import io
import json
import logging
import re
import ssl
import time
import urllib.parse
import threading
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

try:
    import certifi
except ImportError:
    certifi = None

from . import config

log = logging.getLogger("aibot.news")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where()) if certifi else None


def clean(s, n=220):
    return _CTRL.sub(" ", str(s or "")).strip()[:n]


def http_get(url, timeout=15, limit=2_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": "AiBot-RitishLabs/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as r:
        return r.read(limit).decode("utf-8", "replace")


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def parse_forex_factory(text, now):
    raw = json.loads(text)
    if not isinstance(raw, list) or not raw:
        raise ValueError("calendar is empty or not a list")     # fail: the news blackout must not silently turn off
    events, parsed = [], 0
    for e in raw:
        try:
            when = datetime.fromisoformat(str(e["date"]))
        except (KeyError, TypeError, ValueError):
            continue
        parsed += 1
        if str(e.get("impact", "")).lower() not in ("high", "medium"):
            continue
        if not (now - timedelta(hours=6) <= when <= now + timedelta(days=3)):
            continue
        events.append({"kind": "scheduled_event", "scheduled_at": when.astimezone(timezone.utc).isoformat(timespec="minutes"),
                       "currency": clean(e.get("country"), 8), "title": clean(e.get("title"), 100),
                       "impact": clean(e.get("impact"), 8), "forecast": clean(e.get("forecast"), 20),
                       "previous": clean(e.get("previous"), 20)})
    if not parsed:
        raise ValueError("no calendar entry has a readable date")
    events.sort(key=lambda x: x["scheduled_at"])
    return events[:40]


def parse_fred(text, label):
    rows = [r for r in csv.reader(io.StringIO(text))][1:]
    obs = [(r[0], float(r[1])) for r in rows if len(r) >= 2 and r[1] not in (".", "")]
    if not obs:
        raise ValueError("no observations")
    return [{"kind": "published_observation", "series": label, "observation_date": d, "value_percent": v}
            for d, v in obs[-5:]]


def parse_gdelt(text):
    arts = json.loads(text).get("articles", [])
    return [{"kind": "headline", "source": clean(a.get("domain"), 40), "published": clean(a.get("seendate"), 20),
             "title": clean(a.get("title"))} for a in arts[:30]]


def parse_rss(text, source):
    root = ET.fromstring(text)
    items = []
    for it in list(root.iter("item"))[:12]:
        items.append({"kind": "headline", "source": source, "published": clean(it.findtext("pubDate"), 40),
                      "title": clean(it.findtext("title"))})
    if not items:
        raise ValueError("no items in feed")
    return items


class NewsHub:
    def __init__(self, fetch=http_get, ttl=None):
        self.fetch, self.ttl = fetch, ttl or config.NEWS_CACHE_SECONDS
        self.cache = {}   # name -> dict(ok, fetched_at, ok_ts, error, items, ts)
        self._lock = threading.Lock()

    def _provider(self, name, fn, now_ts):
        with self._lock:
            c = self.cache.get(name)
        if c and now_ts - c["ts"] < self.ttl and c["ok"]:
            return c
        try:
            items = fn()
            rec = {"ok": True, "items": items, "error": None}
        except Exception as e:  # provider failures are shown, never fatal
            rec = {"ok": False, "items": c["items"] if c else [], "error": clean(f"{type(e).__name__}: {e}", 160)}
            log.warning("news provider %s failed: %s", name, rec["error"])
        rec["ts"] = now_ts
        rec["fetched_at"] = iso(now_ts) if rec["ok"] else (c or {}).get("fetched_at")
        rec["ok_ts"] = now_ts if rec["ok"] else (c or {}).get("ok_ts")
        with self._lock:
            self.cache[name] = rec
        return rec

    def _fred(self, pool):
        futs = [pool.submit(lambda l=label, s=sid: parse_fred(self.fetch(config.FRED_URL.format(series=s)), l))
                for label, sid in config.FRED_SERIES.items()]
        out = []
        for f in futs:
            out += f.result()
        return out

    def collect(self, now=None):
        now = now or datetime.now(timezone.utc)
        t = now.timestamp()
        q = urllib.parse.urlencode({"query": config.GDELT_QUERY, "mode": "artlist", "format": "json",
                                    "maxrecords": 30, "timespan": "1d", "sort": "datedesc"})
        jobs = {"forexfactory": lambda: parse_forex_factory(self.fetch(config.FOREX_FACTORY_URL), now),
                "gdelt": lambda: parse_gdelt(self.fetch(f"{config.GDELT_URL}?{q}"))}
        for n, u in config.RSS_FEEDS.items():
            jobs[n] = (lambda u=u, n=n: parse_rss(self.fetch(u), n.upper()))
        workers = len(jobs) + 1 + len(config.FRED_SERIES)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="news") as pool:
            futs = {n: pool.submit(self._provider, n, fn, t) for n, fn in jobs.items()}
            futs["fred"] = pool.submit(self._provider, "fred", lambda: self._fred(pool), t)
            got = {n: f.result() for n, f in futs.items()}
        ff, fr, gd = got["forexfactory"], got["fred"], got["gdelt"]
        feeds = {n: got[n] for n in config.RSS_FEEDS}
        recs = {"forexfactory": ff, "fred": fr, "gdelt": gd, **feeds}
        sources = [{"name": n, "ok": r["ok"], "fetched_at": r.get("fetched_at"), "error": r["error"],
                    "count": len(r["items"])} for n, r in recs.items()]
        yields = {}
        for it in fr["items"]:
            yields.setdefault(it["series"], []).append(it)
        headlines = gd["items"] + [h for n in feeds for h in feeds[n]["items"]]
        return {"sources": sources, "all_failed": not any(r["ok"] for r in recs.values()),
                "calendar": ff["items"], "calendar_fetched_at": ff.get("ok_ts"),
                "yields": yields if fr["ok"] else {},
                "headlines": headlines[:60]}
