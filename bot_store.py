# -*- coding: utf-8 -*-
"""
JSON data store for the Telegram bot.

Keeps the same data shape the classic "Free Fire Auto Like" bot used, so the
whole command set (/autolike, /mylike, /myuids, /setlimit, /backup ...) works
the same way, but the actual like requests are executed by `like_engine`
(real account pool, real /LikeProfile calls).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

IST = timezone(timedelta(hours=6))  # Asia/Dhaka
DATA_FILE = Path(config.DATA_DIR) / "bot_data.json"
LOCK = threading.RLock()


def initialize_data() -> Dict[str, Any]:
    return {
        "users": {},
        "auto_like_uids": {},
        "paused_uids": [],
        "active_groups": [],
        "allowed_groups": [],
        "custom_message": "",
        "settings": {
            "daily_like_time": config.DAILY_LIKE_TIME,
            "default_limit": 0,
            "limits": {},
        },
        "total_likes": {},
        "api_stats": {"total_calls": 0, "successful_calls": 0, "failed_calls": 0},
        "daily_usage": {},
        "force_join": {
            "link": config.FORCE_JOIN_LINK,
            "chat": config.FORCE_JOIN_CHAT,
        },
    }


def _migrate(data: Dict[str, Any]) -> Dict[str, Any]:
    base = initialize_data()
    for key, value in base.items():
        data.setdefault(key, value)
    for key, value in base["settings"].items():
        data["settings"].setdefault(key, value)
    for key, value in base["force_join"].items():
        data["force_join"].setdefault(key, value)
    return data


def load_data() -> Dict[str, Any]:
    with LOCK:
        if not DATA_FILE.exists():
            return initialize_data()
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return initialize_data()
            return _migrate(data)
        except Exception:
            return initialize_data()


def save_data(data: Dict[str, Any]) -> None:
    with LOCK:
        try:
            DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = DATA_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, DATA_FILE)
        except Exception:
            pass


# ---------------------------------------------------------------- users / groups
def update_user_info(data: Dict[str, Any], user: Any) -> Dict[str, Any]:
    if user is None:
        return data
    user_id = str(user.id)
    name = (getattr(user, "first_name", "") or "").strip()
    if getattr(user, "last_name", None):
        name = f"{name} {user.last_name}".strip()
    entry = data["users"].setdefault(user_id, {})
    entry["telegram_name"] = name or entry.get("telegram_name", "")
    entry["username"] = getattr(user, "username", None) or entry.get("username", "N/A")
    return data


def update_group_info(data: Dict[str, Any], chat: Any) -> Dict[str, Any]:
    if chat is None:
        return data
    chat_id = str(chat.id)
    groups = data.setdefault("active_groups", [])
    for group in groups:
        if str(group.get("chat_id")) == chat_id:
            group["title"] = getattr(chat, "title", None) or group.get("title", "")
            return data
    groups.append(
        {
            "chat_id": chat_id,
            "title": getattr(chat, "title", None) or "",
            "added_at": datetime.now(IST).isoformat(),
        }
    )
    return data


def format_uid_key(user_id: Any, uid: Any) -> str:
    return f"{user_id}_{uid}"


def parse_uid_key(key: str) -> tuple[Optional[str], Optional[str]]:
    parts = str(key).split("_", 1)
    if len(parts) != 2:
        return None, None
    return parts[0], parts[1]


# ---------------------------------------------------------------- limits
def today() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def usage_today(data: Dict[str, Any], uid: str) -> int:
    entry = data.get("daily_usage", {}).get(str(uid)) or {}
    if entry.get("date") != today():
        return 0
    return int(entry.get("count", 0) or 0)


def bump_usage(data: Dict[str, Any], uid: str, amount: int = 1) -> None:
    entry = data.setdefault("daily_usage", {}).setdefault(str(uid), {})
    if entry.get("date") != today():
        entry["date"] = today()
        entry["count"] = 0
    entry["count"] = int(entry.get("count", 0) or 0) + amount


def limit_for(data: Dict[str, Any], uid: str) -> int:
    limits = data.get("settings", {}).get("limits", {}) or {}
    if str(uid) in limits:
        return int(limits[str(uid)] or 0)
    return int(data.get("settings", {}).get("default_limit", 0) or 0)


# ---------------------------------------------------------------- autolike entries
def active_autolike_entries(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    now = datetime.now(IST)
    paused = set(data.get("paused_uids", []))
    for key, entry in (data.get("auto_like_uids") or {}).items():
        if key in paused or entry.get("paused"):
            continue
        try:
            expiry = datetime.fromisoformat(str(entry.get("expiry_date"))).astimezone(IST)
        except Exception:
            expiry = now
        if expiry <= now:
            continue
        out.append({"key": key, **entry})
    return out


def find_entry(data: Dict[str, Any], uid: str, user_id: Optional[str] = None) -> Optional[str]:
    for key, entry in (data.get("auto_like_uids") or {}).items():
        if str(entry.get("uid")) != str(uid):
            continue
        if user_id is not None and not key.startswith(f"{user_id}_"):
            continue
        return key
    return None
