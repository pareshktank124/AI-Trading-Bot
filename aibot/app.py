"""Entry point: python -m aibot.app [--autostart]"""
import argparse
import logging
import logging.handlers
import sys
import time

from . import config, settings as settings_mod
from .agents import DeepSeekClient, PreviewAI
from .engine import Engine, PreviewNews
from .market_data import MarketData
from .mt5_exec import Executor, LockedMT5
from .news import NewsHub
from .risk_guard import RiskGuard
from .journal import TradeJournal
from .trailing import TrailingStop
from .simulation import Simulation
from .server import serve
from .single_instance import AlreadyRunning, acquire
from .telegram_alerts import TelegramNotifier

log = logging.getLogger("aibot")


class Redactor(logging.Filter):
    def __init__(self, secrets):
        super().__init__()
        self.secrets = secrets

    def filter(self, record):
        msg = record.getMessage()
        for s in self.secrets:
            msg = msg.replace(s, "<hidden>")
        record.msg, record.args = msg, ()
        return True


def setup_logging(s):
    settings_mod.RUNTIME.mkdir(exist_ok=True)
    fh = logging.handlers.RotatingFileHandler(settings_mod.RUNTIME / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    sh = logging.StreamHandler(sys.stdout)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in (fh, sh):
        h.setFormatter(fmt)
        h.addFilter(Redactor(s.secrets))
    logging.basicConfig(level=logging.INFO, handlers=[fh, sh], force=True)


WINE_TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"


def build_mt5(s):
    if s.mode == "preview":
        from .mock_mt5 import MockMT5
        return MockMT5()
    if s.mt5_bridge:
        if not s.bridge_token:
            raise SystemExit("MT5_BRIDGE_TOKEN is not set; run ./run.sh to create one.")
        from .mt5_bridge import BridgeError, BridgeMT5
        mt5 = BridgeMT5("127.0.0.1", s.bridge_port, s.bridge_token)
        try:
            if not mt5.initialize(path=s.mt5_path or WINE_TERMINAL):
                log.error("MT5 initialize failed through the bridge: %s. Is MetaTrader 5 open and signed in?",
                          mt5.last_error())
        except BridgeError as e:
            log.error("MT5 bridge not reachable at 127.0.0.1:%s (%s). The dashboard will show MT5 as disconnected "
                      "until it is.", s.bridge_port, e)
        return mt5
    try:
        import MetaTrader5 as mt5
    except ImportError:
        raise SystemExit("The MetaTrader5 package is Windows-only (64-bit Python). Run pip install -r requirements.txt on Windows.")
    ok = mt5.initialize(path=s.mt5_path) if s.mt5_path else mt5.initialize()
    if not ok:
        log.error("MT5 initialize failed: %s. Is the terminal running and signed in? Is MT5_PATH correct?", mt5.last_error())
    return mt5


def build(s):
    raw = build_mt5(s)
    mt5 = LockedMT5(raw)
    data = MarketData(mt5)
    notifier = TelegramNotifier(s.telegram_token, s.telegram_chat_id)
    alerts = notifier if s.mode in ("demo", "live") else None
    guard = RiskGuard(mt5, s.magic, s.mode, alerts, settings_mod.RUNTIME / "risk_state.json")
    ex = Executor(mt5, data, s.mode, s.magic, alerts, guard=guard)
    if s.mode == "preview":
        ai, news = PreviewAI(), PreviewNews()
    else:
        ai, news = DeepSeekClient(s.deepseek_api_key, s.deepseek_model, url=s.deepseek_api_base or None), NewsHub()
        if not s.deepseek_api_key:
            log.warning("DEEPSEEK_API_KEY is not set; scans will fail at the AI stages.")
    journal = TradeJournal(settings_mod.RUNTIME / "journal.sqlite3")
    trailing = TrailingStop(mt5, data, ex, s.mode, alerts)
    eng = Engine(s, mt5, data, ex, ai, news, notifier, audit_path=settings_mod.RUNTIME / "audit.jsonl", guard=guard,
                 journal=journal, trailing=trailing)
    eng.journal_stats = journal.stats(s.mode)         # scorecard survives restarts
    return eng, notifier, raw


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--autostart", action="store_true", help="start the scheduler immediately")
    args = ap.parse_args(argv)
    s = settings_mod.load()
    setup_logging(s)
    try:
        acquire(settings_mod.RUNTIME)
    except AlreadyRunning as e:
        log.error("%s", e)
        return 3
    for w in s.warnings:
        log.warning(w)
    eng, notifier, raw = build(s)
    sim = Simulation(real_status=lambda: {k: eng.state()["scheduler"][k] for k in ("running", "scanning", "next_run_at")})
    try:
        srv = serve(eng, sim, s.port)
    except OSError as e:
        log.error("Cannot bind 127.0.0.1:%s (%s). Is Ai Bot already running?", s.port, e)
        return 3
    eng.start_threads()
    notifier.start()
    if args.autostart or config.AUTO_START_SCHEDULER:
        eng.start_scheduler()
    log.info("Ai Bot by Ritish Labs - mode=%s - dashboard http://127.0.0.1:%s", s.mode, s.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        eng.stop()
        notifier.stop()
        try:
            raw.shutdown()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
