"""Loads .env and environment variables. Secrets never leave this object."""
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"
MODES = ("preview", "observe", "demo", "live")


def parse_env_file(path):
    out = {}
    if not Path(path).is_file():
        return out
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def resolve_mt5_path(raw):
    """Accepts install dir, terminal64.exe, or the exe path without '.exe'."""
    raw = (raw or "").strip().strip('"')
    if not raw:
        return None
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", raw):
        # A Windows path inside Wine (macOS): it can't be checked on disk here.
        w = PureWindowsPath(raw)
        if w.suffix.lower() == ".exe":
            return str(w)
        if w.name.lower().startswith("terminal"):
            return str(w.with_name(w.name + ".exe"))
        return str(w / "terminal64.exe")
    p = Path(raw)
    if p.is_dir():
        p = p / "terminal64.exe"
    elif p.suffix.lower() != ".exe":
        p = p.with_name(p.name + ".exe")
    return str(p)


def resolve_deepseek_url(raw):
    """Accepts either a base URL (e.g. .../v1) or a full /chat/completions URL."""
    raw = (raw or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/chat/completions"):
        return raw
    return f"{raw}/chat/completions"


@dataclass
class Settings:
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-flash"
    deepseek_api_base: str = ""
    mt5_path: str = ""
    mode: str = "demo"
    magic: int = 8765001
    port: int = 8765
    telegram_token: str = ""
    telegram_chat_id: str = ""
    mt5_bridge: bool = False          # macOS: reach MT5 through aibot/mt5_bridge_server.py under Wine
    bridge_port: int = 8766
    bridge_token: str = ""
    warnings: tuple = ()

    @property
    def secrets(self):
        return [s for s in (self.deepseek_api_key, self.telegram_token, self.bridge_token) if s]

    def public(self):
        return {"mode": self.mode, "model": self.deepseek_model, "magic": self.magic,
                "port": self.port, "deepseek_configured": bool(self.deepseek_api_key),
                "telegram_configured": bool(self.telegram_token and self.telegram_chat_id),
                "mt5_path_set": bool(self.mt5_path)}


def load(env_path=None, environ=None):
    data = parse_env_file(env_path or ROOT / ".env")
    data.update({k: v for k, v in (environ if environ is not None else os.environ).items()
                 if k.startswith(("DEEPSEEK_", "MT5_", "BOT_", "TELEGRAM_"))})
    warnings = []
    mode = (data.get("BOT_MODE") or "preview").strip().lower()
    if mode not in MODES:
        warnings.append(f"BOT_MODE '{mode}' is not one of {MODES}; using preview.")
        mode = "preview"

    def as_int(key, default):
        try:
            return int(str(data.get(key) or default).strip())     # blank means "use the default"
        except ValueError:
            warnings.append(f"{key} is not an integer; using {default}.")
            return default

    port = as_int("BOT_PORT", 8765)
    if not 1 <= port <= 65535:
        warnings.append("BOT_PORT out of range; using 8765.")
        port = 8765
    bridge_port = as_int("MT5_BRIDGE_PORT", 8766)
    if not 1 <= bridge_port <= 65535:
        warnings.append("MT5_BRIDGE_PORT out of range; using 8766.")
        bridge_port = 8766
    flag = (data.get("MT5_BRIDGE") or "").strip().lower()
    bridge = sys.platform == "darwin" if flag == "" else flag in ("1", "true", "yes", "on")
    return Settings(
        deepseek_api_key=(data.get("DEEPSEEK_API_KEY") or "").strip(),
        deepseek_model=(data.get("DEEPSEEK_MODEL") or "deepseek-flash").strip(),
        deepseek_api_base=resolve_deepseek_url(data.get("DEEPSEEK_API_BASE")),
        mt5_path=resolve_mt5_path(data.get("MT5_PATH")) or "",
        mode=mode, magic=as_int("BOT_MAGIC", 8765001), port=port,
        telegram_token=(data.get("TELEGRAM_BOT_TOKEN") or "").strip(),
        telegram_chat_id=(data.get("TELEGRAM_CHAT_ID") or "").strip(),
        mt5_bridge=bridge, bridge_port=bridge_port, bridge_token=(data.get("MT5_BRIDGE_TOKEN") or "").strip(),
        warnings=tuple(warnings))
