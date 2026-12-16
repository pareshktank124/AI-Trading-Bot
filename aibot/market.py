"""Pure market calculations. Candles are dicts: time, open, high, low, close, volume."""
import math
from datetime import datetime, timezone


def is_weekend_utc(now=None):
    now = now or datetime.now(timezone.utc)
    return now.weekday() >= 5


def ema_series(values, n):
    if len(values) < n:
        return [None] * len(values)
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out = [None] * (n - 1) + [e]
    for v in values[n:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def sma_last(values, n):
    return sum(values[-n:]) / n if len(values) >= n else None


def rsi_series(closes, n=14):
    """Wilder RSI. Index i holds the RSI after candle i; None until n changes exist."""
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n

    def val(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[n] = val(ag, al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = val(ag, al)
    return out


def atr_series(candles, n=14):
    """Wilder ATR."""
    out = [None] * len(candles)
    if len(candles) <= n:
        return out
    tr = [candles[0]["high"] - candles[0]["low"]]
    for i in range(1, len(candles)):
        c, pc = candles[i], candles[i - 1]["close"]
        tr.append(max(c["high"] - c["low"], abs(c["high"] - pc), abs(c["low"] - pc)))
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(candles)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def swing_points(candles, k=2):
    """Swing highs/lows: strictly beyond k neighbours on each side. Returns (highs, lows) of (index, price)."""
    highs, lows = [], []
    for i in range(k, len(candles) - k):
        h, l = candles[i]["high"], candles[i]["low"]
        nb = [candles[j] for j in range(i - k, i + k + 1) if j != i]
        if all(h > c["high"] for c in nb):
            highs.append((i, h))
        if all(l < c["low"] for c in nb):
            lows.append((i, l))
    return highs, lows


def cluster_prices(prices, max_gap):
    """Group sorted prices whose neighbour gap <= max_gap. Returns [{price, touches}]."""
    out, group = [], []
    for p in sorted(prices):
        if group and p - group[-1] > max_gap:
            out.append({"price": sum(group) / len(group), "touches": len(group)})
            group = []
        group.append(p)
    if group:
        out.append({"price": sum(group) / len(group), "touches": len(group)})
    return out


def daily_pivots(d1):
    h, l, c = d1[-1]["high"], d1[-1]["low"], d1[-1]["close"]
    p = (h + l + c) / 3.0
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + (h - l), "S2": p - (h - l)}


def compute_levels(m15, d1, atr, mid, min_touches=3):
    highs, lows = swing_points(m15)
    dh, dl = swing_points(d1)
    prices = [p for _, p in highs + lows] + [p for _, p in dh + dl]
    levels = [{"price": v, "kind": "pivot", "label": k, "touches": 1}
              for k, v in daily_pivots(d1).items()]
    for c in cluster_prices(prices, 0.5 * atr):
        if c["touches"] >= min_touches:
            levels.append({"price": c["price"], "kind": "cluster",
                           "label": f"cluster x{c['touches']}", "touches": c["touches"]})
    below = [l for l in levels if l["price"] < mid]
    above = [l for l in levels if l["price"] > mid]
    support = max(below, key=lambda l: l["price"]) if below else None
    resistance = min(above, key=lambda l: l["price"]) if above else None
    return {"levels": sorted(levels, key=lambda l: l["price"]),
            "support": support, "resistance": resistance,
            "swing_highs": len(highs), "swing_lows": len(lows)}


def analyze(m15, d1, bid, ask):
    closes = [c["close"] for c in m15]
    e20, e50, e200 = (ema_series(closes, n)[-1] for n in (20, 50, 200))
    rsi = rsi_series(closes)
    atr = atr_series(m15)
    d_closes = [c["close"] for c in d1]
    sma20 = sma_last(d_closes, 20)
    vals = [e20, e50, e200, rsi[-1], atr[-1], sma20]
    if any(v is None or not math.isfinite(v) for v in vals) or atr[-1] <= 0:
        raise ValueError("insufficient history for indicators")
    mid = (bid + ask) / 2.0
    lv = compute_levels(m15, d1, atr[-1], mid)
    return {
        "bid": bid, "ask": ask, "mid": mid,
        "indicators": {"ema20": e20, "ema50": e50, "ema200": e200, "rsi14": rsi[-1],
                       "atr14": atr[-1], "daily_sma20": sma20},
        "levels": lv,
        "rsi_series": [None if v is None else round(v, 2) for v in rsi[-50:]],
    }
