# -*- coding: utf-8 -*-
"""
Central config — merged project (Fflike + FflikeBd).

Everything can be overridden from environment variables or a .env file
next to this file. Values are read once at import time.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    """Tiny .env loader (no extra dependency needed)."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except Exception:
        pass


_load_dotenv()


def _get(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default)).strip()


def _get_int(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)))
    except Exception:
        return default


def _get_list(name: str, default: str = "") -> list[str]:
    raw = _get(name, default)
    return [x.strip() for x in raw.split(",") if x.strip()]


# ---------------------------------------------------------------- game
OB_VERSION = _get("OB_VERSION", "OB56")
APP_VERSION = _get("APP_VERSION", "1.135.3")
GAME_VERSION = _get("GAME_VERSION", "1.135.3")
GAME_VERSION_CODE = _get("GAME_VERSION_CODE", "2019121489")

# ---------------------------------------------------------------- paths
ACCOUNTS_DIR = Path(_get("ACCOUNTS_DIR", str(BASE_DIR / "accounts")))
DATA_DIR = Path(_get("DATA_DIR", str(BASE_DIR / "data")))
LOG_DIR = Path(_get("LOG_DIR", str(BASE_DIR / "logs")))
for _d in (ACCOUNTS_DIR, DATA_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- api
API_KEY = _get("API_KEY", "")              # empty = open (LAN/dev)
ADMIN_KEY = _get("ADMIN_KEY", "")          # protects /gen-tokens, /reset-cache
HOST = _get("HOST", "0.0.0.0")
PORT = _get_int("PORT", 5001)

# ---------------------------------------------------------------- like engine
JWT_API_URLS = _get_list(
    "JWT_API_URLS",
    _get("JWT_API_URL", "https://all-in-one-jwt.vercel.app/api/token"),
)
JWT_TIMEOUT = _get_int("JWT_TIMEOUT", 10)
TOKEN_MAX_AGE = _get_int("TOKEN_MAX_AGE", 86400)
FAILED_TTL = _get_int("FAILED_TTL", 300)
LIKE_TOTAL_TIMEOUT = _get_int("LIKE_TOTAL_TIMEOUT", 60)
LIKE_CONCURRENCY = _get_int("LIKE_CONCURRENCY", 25)
LIKE_MAX_ACCOUNTS = _get_int("LIKE_MAX_ACCOUNTS", 2000)
TOKEN_RACE_TIMEOUT = _get_int("TOKEN_RACE_TIMEOUT", 20)
TOKEN_RACE_LIMIT = _get_int("TOKEN_RACE_LIMIT", 15)
VERIFY_ATTEMPTS = _get_int("VERIFY_ATTEMPTS", 3)
VERIFY_DELAY = _get_int("VERIFY_DELAY", 2)

# ---------------------------------------------------------------- telegram
BOT_TOKEN = _get("BOT_TOKEN", "")
OWNER_ID = _get_int("OWNER_ID", 0)
ALLOWED_IDS = [int(x) for x in _get_list("ALLOWED_IDS", str(OWNER_ID) if OWNER_ID else "") if x.isdigit()]
RUN_BOT = _get("RUN_BOT", "0") == "1"
MAX_GEN_PER_REQUEST = _get_int("MAX_GEN_PER_REQUEST", 50)

# ---------------------------------------------------------------- bot behaviour
# Daily auto-like time (Asia/Dhaka) used until /settime changes it.
DAILY_LIKE_TIME = _get("DAILY_LIKE_TIME", "05:00")
# Force-join: channel link shown to users + chat id/@username used for the check.
FORCE_JOIN_LINK = _get("FORCE_JOIN_LINK", "")
FORCE_JOIN_CHAT = _get("FORCE_JOIN_CHAT", "")
# 1 = /like only works inside groups, 0 = groups and private chats.
LIKE_GROUP_ONLY = _get("LIKE_GROUP_ONLY", "1") == "1"
# How long an account that hit its daily like limit is skipped (seconds).
DAILY_LIMIT_TTL = _get_int("DAILY_LIMIT_TTL", 21600)
# How many accounts are tried per token race round.
TOKEN_ROUNDS = _get_int("TOKEN_ROUNDS", 6)

# ---------------------------------------------------------------- misc
LOG_LEVEL = _get("LOG_LEVEL", "INFO").upper()
SSL_VERIFY = _get("SSL_VERIFY", "0") == "1"
