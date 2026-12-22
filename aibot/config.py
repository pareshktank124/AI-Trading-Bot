"""Operator-editable defaults. Secrets belong in .env, never here."""

# --- Scheduler -------------------------------------------------------------
SCAN_INTERVAL_MINUTES = 15       # startup interval; dashboard may lower it to 1
MIN_INTERVAL_MINUTES = 1
MAX_INTERVAL_MINUTES = 240
AUTO_START_SCHEDULER = False     # True: begin scanning as soon as the app starts

# --- Risk ------------------------------------------------------------------
RISK_PERCENT = 1.0               # % of account balance risked per trade
MIN_RISK_PERCENT = 0.1
MAX_RISK_PERCENT = 2.0

# --- Portfolio risk limits (enforced in Python; every check fails closed for new entries) ----------
MAX_OPEN_POSITIONS = 3           # bot positions open at once
MAX_TOTAL_RISK_PERCENT = 3.0     # sum of open risk (price to stop) across bot positions, % of balance
MAX_CURRENCY_RISK_PERCENT = 2.0  # net risk on any one currency / asset group
DAILY_LOSS_STOP_PERCENT = 3.0    # no new entries once equity is this far below the UTC day's start
NEWS_BLACKOUT_MINUTES_BEFORE = 15
NEWS_BLACKOUT_MINUTES_AFTER = 15
NEWS_BLACKOUT_IMPACTS = ("high",)
CALENDAR_MAX_AGE_HOURS = 12      # older (or missing) calendar blocks new entries
SIGNAL_MAX_HOURS = 48            # journal: a setup that hits neither stop nor target by then is EXPIRED

# --- Break-even + trailing stop on bot positions (runs every ACCOUNT_REFRESH_SECONDS; only ever tightens) -------
TRAIL_START_ATR = 0.5            # profit (in M15 ATR) at which the stop first moves to entry +/- spread
TRAIL_DISTANCE_ATR = 1.0         # then the stop follows this far behind price
TRAIL_MIN_STEP_ATR = 0.1         # skip moves smaller than this (avoids order spam)
TRAIL_ATR_BARS = 100             # closed M15 candles used for the trailing ATR(14)
TRAIL_MAX_SPREAD_ATR = 0.25      # spread wider than this (news, rollover): wait instead of moving the stop
TRAIL_RETRY_SECONDS = 60         # after a rejected stop change, wait this long before trying that position again

# --- Eligibility -----------------------------------------------------------
QUOTE_MAX_AGE_SECONDS = 90
# Broker server time vs UTC, in whole hours (e.g. 3 for GMT+3, 0 for Exness). Setting it is the most reliable
# option. None = auto-detect from a live 24/7 quote (a stale feed can be mistaken for another offset).
BROKER_UTC_OFFSET_HOURS = None
AUTO_OFFSET_HOURS = range(-3, 5)       # offsets auto-detection will accept
OFFSET_CHANGE_CONFIRMATIONS = 3        # consecutive hourly agreements before a changed offset (DST) is adopted
MIN_M15_CANDLES = 200            # EMA 200 needs 200 closed candles
MIN_D1_CANDLES = 21              # SMA 20 plus the pivot day
M15_FETCH, D1_FETCH = 300, 100
M15_SEND, D1_SEND = 20, 10
WEEKEND_SYMBOLS = ("BTCUSD", "ETHUSD")   # only these trade on Saturday/Sunday UTC

# --- Setup validation / execution -------------------------------------------
MIN_REWARD_RISK = 1.5
MAX_ENTRY_DRIFT_ATR = 0.25       # |entry - live quote| allowed, in M15 ATR
DEVIATION_POINTS = 20            # max slippage sent with market orders
UNKNOWN_BLOCK_SECONDS = 3600     # block a symbol after an uncertain submission
CLOSE_CONFIRM_TRIES = 10
CLOSE_CONFIRM_SLEEP = 0.5
ACCOUNT_REFRESH_SECONDS = 5

# --- Watchlist: canonical name -> broker symbol candidates, first is tried first.
# Default aliases follow Exness-style naming. Edit for your broker.
INSTRUMENTS = [
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "XAUUSD", "BTCUSD", "ETHUSD", "USOIL", "NASDAQ",
]
BROKER_SYMBOLS = {
    "EURUSD": ["EURUSDm", "EURUSD"], "GBPUSD": ["GBPUSDm", "GBPUSD"], "USDJPY": ["USDJPYm", "USDJPY"],
    "USDCHF": ["USDCHFm", "USDCHF"], "USDCAD": ["USDCADm", "USDCAD"], "AUDUSD": ["AUDUSDm", "AUDUSD"],
    "NZDUSD": ["NZDUSDm", "NZDUSD"], "XAUUSD": ["XAUUSDm", "XAUUSD"], "BTCUSD": ["BTCUSDm", "BTCUSD"],
    "ETHUSD": ["ETHUSDm", "ETHUSD"],
    "USOIL": ["USOILm", "USOIL", "XTIUSDm", "XTIUSD"],
    "NASDAQ": ["USTECm", "USTEC", "NAS100m", "NAS100", "US100"],
}

_FX = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD")
# Exposure per +1 unit of a BUY: which currency / asset groups the trade is long (+1) or short (-1).
EXPOSURE = {n: {n[:3]: 1, n[3:]: -1} for n in _FX}
EXPOSURE.update({"XAUUSD": {"XAU": 1, "USD": -1}, "BTCUSD": {"CRYPTO": 1, "USD": -1},
                 "ETHUSD": {"CRYPTO": 1, "USD": -1}, "USOIL": {"OIL": 1}, "NASDAQ": {"NASDAQ": 1}})
# Calendar currencies whose high-impact events black out new entries on the instrument.
NEWS_CURRENCIES = {n: [n[:3], n[3:]] for n in _FX}
NEWS_CURRENCIES.update({n: ["USD"] for n in ("XAUUSD", "BTCUSD", "ETHUSD", "USOIL", "NASDAQ")})

# --- News sources ------------------------------------------------------------
NEWS_CACHE_SECONDS = 1800
FOREX_FACTORY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
FRED_SERIES = {"US2Y": "DGS2", "US10Y": "DGS10"}
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_QUERY = ('("federal reserve" OR ECB OR "crude oil" OR gold OR bitcoin OR ethereum '
               'OR nasdaq OR "us dollar" OR yen OR inflation) sourcelang:english')
RSS_FEEDS = {
    "fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "ecb": "https://www.ecb.europa.eu/rss/press.html",
    "eia": "https://www.eia.gov/rss/todayinenergy.xml",
}

DEEPSEEK_URL = "https://api.tokenrouter.com/v1"

