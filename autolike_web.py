# -*- coding: utf-8 -*-
"""
FF AutoLike system (merged from FflikeBd) wired into the Bad GLORY web panel.

The Telegram bot from FflikeBd is intentionally NOT included — every bot
command has an HTTP endpoint + web UI equivalent here:

  /like, /check, /mylike, /myuids, /autolike, /status, /setmessage, /setgroup,
  /removeuid, /pauseuid, /resumeuid, /extend, /resetlikes, /allstats, /settime,
  /setlimit, /runnow, /accs, /addacc, /accfile, /gen, /stats, /reset,
  /ownerbroadcast, /backup, /restore

Storage: bot_store (data/bot_data.json) + accounts/account_*.txt (account_store)
Engine:  like_engine (guest accounts -> JWT -> /LikeProfile -> verify)
"""
from __future__ import annotations

import asyncio
import io
import json
import time
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import aiohttp.web as web

import account_store
import bot_store as store
import config
import guest_addon
import like_engine

_CTX: Dict[str, Any] = {}
_SCHED_TASK: Optional[asyncio.Task] = None
_JOB_LOCK = threading.Lock()
_LAST_JOB: Dict[str, Any] = {}

_GEN_STATE: Dict[str, Any] = {
    "active": False,
    "region": "BD",
    "total": 0,
    "created": 0,
    "log": [],
    "started_at": 0,
    "result": None,
}

VALID_REGIONS = ["BD", "IND", "ID", "ME", "PK", "RU", "BR", "US", "SAC", "NA"]


# ------------------------------------------------------------------ context
def setup(**ctx: Any) -> None:
    _CTX.update(ctx)


def _push_live(kind: str, data: Dict[str, Any]) -> None:
    fn = _CTX.get("push_live")
    if fn:
        try:
            fn(kind, data)
        except Exception:
            pass


def pool_regions() -> List[Dict[str, Any]]:
    """Only the regions that actually have accounts loaded are returned."""
    out: List[Dict[str, Any]] = []
    st = getattr(like_engine, "STATE", None)
    tokens = set()
    failed = set()
    if st is not None:
        try:
            with st.lock:
                tokens = set(st.tokens.keys())
                failed = set(st.failed.keys())
        except Exception:
            pass
    for fam in ("BD", "IND", "US"):
        try:
            accs = account_store.list_accounts(fam)
        except Exception:
            accs = []
        if not accs:
            continue
        uids = [str(a.get("uid")) for a in accs]
        ready = sum(1 for u in uids if u not in failed)
        out.append({
            "region": fam,
            "accounts": len(accs),
            "ready": ready,
            "tokens": sum(1 for u in uids if u in tokens),
            "online": True,
        })
    return out


def _current_user(request):
    fn = _CTX.get("current_user")
    return fn(request) if fn else None


def _is_admin(session: Any) -> bool:
    return bool(session and session.get("is_admin"))


def _j(data: Dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def _region_from(raw: Any) -> str:
    reg = account_store.normalize_region(str(raw or "BD"))
    if reg in VALID_REGIONS:
        return reg
    return "BD"


async def _in_exec(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))


def _remember(entry: Dict[str, Any]) -> None:
    try:
        data = store.load_data()
        log_rows = data.setdefault("like_log", [])
        log_rows.insert(0, entry)
        if len(log_rows) > 300:
            del log_rows[300:]
        store.save_data(data)
    except Exception:
        pass


def _like_log_entry(result: Dict[str, Any], source: str, owner: str, uid: Any, region: str) -> Dict[str, Any]:
    return {
        "time": time.time(),
        "when": datetime.now(store.IST).strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "owner": str(owner or ""),
        "uid": str(uid),
        "region": region,
        "ok": bool(result.get("LikesGivenByAPI") or 0) and int(result.get("status") or 0) == 1,
        "given": int(result.get("LikesGivenByAPI") or 0),
        "before": result.get("LikesbeforeCommand"),
        "after": result.get("LikesafterCommand"),
        "nickname": result.get("PlayerNickname") or "",
        "level": result.get("PlayerLevel"),
        "accounts_ok": result.get("accounts_ok"),
        "accounts_used": result.get("accounts_used"),
        "elapsed": result.get("elapsed"),
        "error": result.get("error") or "",
    }


def _record_like_stats(owner: str, uid: str, result: Dict[str, Any]) -> None:
    given = int(result.get("LikesGivenByAPI") or 0)
    data = store.load_data()
    store.bump_usage(data, str(uid), 1)
    api = data.setdefault("api_stats", {})
    api["total_calls"] = int(api.get("total_calls") or 0) + 1
    if given > 0:
        api["successful_calls"] = int(api.get("successful_calls") or 0) + 1
        stat = data.setdefault("total_likes", {}).setdefault(str(owner), {"count": 0, "days": 0})
        stat["count"] = int(stat.get("count") or 0) + given
        stat["days"] = int(stat.get("days") or 0) + 1
    else:
        api["failed_calls"] = int(api.get("failed_calls") or 0) + 1
    key = store.find_entry(data, str(uid), owner)
    if key and key in data.get("auto_like_uids", {}):
        e = data["auto_like_uids"][key]
        e["total_likes"] = int(e.get("total_likes") or 0) + given
        e["last_run"] = datetime.now(store.IST).isoformat()
    store.save_data(data)


# ------------------------------------------------------------------ account pool helpers
def add_created_accounts(region: str, accounts: List[Dict[str, Any]], source: str = "bad_glory") -> Dict[str, Any]:
    """Push guest accounts created by the Bad GLORY squad builder into the like pool."""
    entries = []
    for a in accounts or []:
        uid = str(a.get("uid") or "").strip()
        pwd = str(a.get("password") or "").strip()
        if uid and pwd:
            entries.append({"uid": uid, "password": pwd})
    if not entries:
        return {"added": 0, "duplicate": 0, "invalid": 0}
    try:
        return account_store.add_accounts(_region_from(region), entries, source=source)
    except Exception:
        return {"added": 0, "duplicate": 0, "invalid": 0}


def sync_teams_to_pool() -> Dict[str, Any]:
    """Make sure accounts previously created by the squad builder exist in the txt pool."""
    total = {"added": 0, "duplicate": 0, "invalid": 0}
    loader = _CTX.get("load_teams")
    if not loader:
        return total
    try:
        teams = loader() or []
    except Exception:
        return total
    for t in teams:
        res = add_created_accounts(str(t.get("region") or "BD"), t.get("accounts") or [], source="team_sync")
        for k in total:
            total[k] += int(res.get(k) or 0)
    return total


def collect_all_accounts() -> List[Dict[str, Any]]:
    """Union of the account txt pool and every account created by squad launches."""
    merged: Dict[str, Dict[str, Any]] = {}
    for fam in ("BD", "IND", "US"):
        for a in account_store.list_accounts(fam):
            merged[str(a["uid"])] = {
                "uid": str(a["uid"]),
                "password": str(a["password"]),
                "nickname": "",
                "level": None,
                "region": fam,
                "status": "",
                "source": "pool",
                "clan_id": "",
                "group_id": "",
            }
    loader = _CTX.get("load_teams")
    bot_state = _CTX.get("bot_state")
    teams = []
    if loader:
        try:
            teams = loader() or []
        except Exception:
            teams = []
    for t in teams:
        reg = str(t.get("region") or "BD").upper()
        for a in t.get("accounts", []):
            uid = str(a.get("uid") or "").strip()
            if not uid:
                continue
            live = {}
            if bot_state is not None:
                try:
                    live = bot_state.get_account(uid) or bot_state.get_account(str(a.get("account_id") or "")) or {}
                except Exception:
                    live = {}
            row = merged.setdefault(uid, {"uid": uid, "password": str(a.get("password") or ""), "nickname": "", "level": None, "region": reg, "status": "", "source": "squad", "clan_id": "", "group_id": ""})
            row["password"] = str(a.get("password") or row.get("password") or "")
            row["nickname"] = str(live.get("nickname") or a.get("nickname") or a.get("name") or row.get("nickname") or "")
            row["level"] = int(live.get("level") or a.get("level") or 0) or row.get("level")
            row["region"] = str(live.get("region") or reg)
            row["status"] = str(live.get("status") or row.get("status") or "")
            row["source"] = "squad"
            row["clan_id"] = str(t.get("clan_id") or "")
            row["group_id"] = str(t.get("group_id") or "")
    rows = list(merged.values())
    rows.sort(key=lambda r: (str(r.get("source") != "squad"), str(r.get("region")), str(r.get("uid"))))
    return rows


# ------------------------------------------------------------------ daily job
def run_daily_job_sync(triggered_by: str = "scheduler") -> Dict[str, Any]:
    if not _JOB_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "daily job is already running"}
    started = time.time()
    done = skipped = failures = total_given = 0
    try:
        data = store.load_data()
        entries = store.active_autolike_entries(data)
        for item in entries:
            uid = str(item.get("uid") or "").strip()
            region = _region_from(item.get("region") or "BD")
            if not uid.isdigit():
                skipped += 1
                continue
            data = store.load_data()
            limit = store.limit_for(data, uid)
            if limit > 0 and store.usage_today(data, uid) >= limit:
                skipped += 1
                continue
            try:
                result = like_engine.like_uid(uid, region)
            except Exception as exc:
                result = {"status": 0, "error": f"{type(exc).__name__}: {exc}", "LikesGivenByAPI": 0}
            given = int(result.get("LikesGivenByAPI") or 0)
            total_given += given
            done += 1
            if given <= 0:
                failures += 1
            owner = str(item.get("owner") or str(item.get("key") or "").split("_", 1)[0])
            _record_like_stats(owner, uid, result)
            _remember(_like_log_entry(result, f"auto:{triggered_by}", owner, uid, region))
            time.sleep(0.4)
        summary = {
            "ok": True,
            "entries": len(entries),
            "done": done,
            "skipped": skipped,
            "failed": failures,
            "likes": total_given,
            "elapsed": round(time.time() - started, 1),
            "at": time.time(),
            "triggered_by": triggered_by,
        }
        _LAST_JOB.clear()
        _LAST_JOB.update(summary)
        return summary
    finally:
        _JOB_LOCK.release()


async def _scheduler_loop() -> None:
    while True:
        try:
            data = store.load_data()
            raw = str((data.get("settings") or {}).get("daily_like_time") or config.DAILY_LIKE_TIME)
            try:
                hh, mm = [int(x) for x in raw.split(":")[:2]]
            except Exception:
                hh, mm = 5, 0
            now = datetime.now(store.IST)
            target = now.replace(hour=hh % 24, minute=mm % 60, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            wait = max(5.0, (target - now).total_seconds())
            await asyncio.sleep(wait)
            await _in_exec(run_daily_job_sync, "scheduler")
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(30)


def start_scheduler() -> None:
    global _SCHED_TASK
    if _SCHED_TASK is not None and not _SCHED_TASK.done():
        return
    try:
        loop = asyncio.get_running_loop()
        _SCHED_TASK = loop.create_task(_scheduler_loop())
    except Exception:
        _SCHED_TASK = None


# ================================================================== user routes
async def api_like_stats(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    data = store.load_data()
    username = str(s.get("username") or "")
    stat = (data.get("total_likes") or {}).get(username) or {"count": 0, "days": 0}
    entries = [v for k, v in (data.get("auto_like_uids") or {}).items() if str(k).startswith(f"{username}_")]
    eng = like_engine.stats()
    return _j({
        "ok": True,
        "engine": eng,
        "my": {"total_likes": int(stat.get("count") or 0), "days": int(stat.get("days") or 0), "entries": len(entries)},
        "daily_time": str((data.get("settings") or {}).get("daily_like_time") or config.DAILY_LIKE_TIME),
        "regions": pool_regions(),
    })


async def api_like_check(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    uid = str(request.query.get("uid") or "").strip()
    if not uid.isdigit():
        return _j({"ok": False, "error": "uid must be numeric"}, 400)
    region = _region_from(request.query.get("region") or "BD")
    info = await _in_exec(like_engine.check_account, uid, region)
    return _j({"ok": bool(info.get("status") == 1), "region": region, "info": info})


async def api_like_send(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    uid = str(body.get("uid") or "").strip()
    region = _region_from(body.get("region") or "BD")
    if not uid.isdigit():
        return _j({"ok": False, "error": "uid must be numeric"}, 400)
    data = store.load_data()
    limit = store.limit_for(data, uid)
    if limit > 0 and store.usage_today(data, uid) >= limit:
        return _j({"ok": False, "error": f"Daily limit reached for UID {uid} ({limit}/day)"}, 429)
    result = await _in_exec(like_engine.like_uid, uid, region)
    owner = str(s.get("username") or "")
    _record_like_stats(owner, uid, result)
    _remember(_like_log_entry(result, "manual", owner, uid, region))
    _push_live("like", {"uid": uid, "region": region, "ok": int(result.get("status") or 0) == 1,
                        "given": int(result.get("LikesGivenByAPI") or 0), "nickname": str(result.get("PlayerNickname") or "")})
    return _j({"ok": int(result.get("status") or 0) == 1, "region": region, "result": result})


async def api_like_my(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    username = str(s.get("username") or "")
    data = store.load_data()
    stat = (data.get("total_likes") or {}).get(username) or {"count": 0, "days": 0}
    paused = set(data.get("paused_uids") or [])
    now = datetime.now(store.IST)
    rows = []
    for key, entry in (data.get("auto_like_uids") or {}).items():
        if not str(key).startswith(f"{username}_"):
            continue
        try:
            exp = datetime.fromisoformat(str(entry.get("expiry_date"))).astimezone(store.IST)
        except Exception:
            exp = now
        rows.append({
            "key": key,
            "uid": str(entry.get("uid")),
            "region": entry.get("region"),
            "expiry_date": str(entry.get("expiry_date"))[:10],
            "paused": bool(entry.get("paused") or key in paused),
            "expired": exp <= now,
            "last_run": entry.get("last_run"),
            "total_likes": int(entry.get("total_likes") or 0),
        })
    rows.sort(key=lambda r: r["uid"])
    return _j({"ok": True, "total_likes": int(stat.get("count") or 0), "days": int(stat.get("days") or 0), "entries": rows})


async def api_like_autolike_add(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    uid = str(body.get("uid") or "").strip()
    region = _region_from(body.get("region") or "BD")
    try:
        days = int(body.get("days") or 0)
    except Exception:
        days = 0
    if not uid.isdigit():
        return _j({"ok": False, "error": "uid must be numeric"}, 400)
    if days <= 0:
        return _j({"ok": False, "error": "days must be a positive number"}, 400)
    owner = str(s.get("username") or "")
    key = store.format_uid_key(owner, uid)
    data = store.load_data()
    expiry = (datetime.now(store.IST) + timedelta(days=days)).isoformat()
    auto = data.setdefault("auto_like_uids", {})
    if key in auto:
        try:
            existing = datetime.fromisoformat(auto[key]["expiry_date"]).astimezone(store.IST)
            expiry = (existing + timedelta(days=days)).isoformat()
        except Exception:
            pass
        auto[key]["expiry_date"] = expiry
        auto[key]["region"] = region
        action = "updated"
    else:
        auto[key] = {
            "uid": uid,
            "region": region,
            "expiry_date": expiry,
            "owner": owner,
            "paused": False,
            "last_run": None,
            "total_likes": 0,
        }
        action = "activated"
    if key in data.get("paused_uids", []):
        data["paused_uids"].remove(key)
    store.save_data(data)

    async def _first_like():
        try:
            res = await _in_exec(like_engine.like_uid, uid, region)
            _record_like_stats(owner, uid, res)
            _remember(_like_log_entry(res, "autolike_first", owner, uid, region))
        except Exception:
            pass

    try:
        asyncio.create_task(_first_like())
    except Exception:
        pass
    return _j({"ok": True, "action": action, "key": key, "uid": uid, "region": region, "days": days, "expiry_date": expiry[:10]})


async def api_like_autolike_action(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    return _j(_autolike_action_core(body, str(s.get("username") or ""), _is_admin(s)))


def _autolike_action_core(body: Dict[str, Any], actor: str, admin: bool) -> Dict[str, Any]:
    action = str(body.get("action") or "").strip().lower()
    key = str(body.get("key") or "").strip()
    uid = str(body.get("uid") or "").strip()
    data = store.load_data()
    auto = data.get("auto_like_uids") or {}
    if not key and uid:
        key = store.find_entry(data, uid, None if admin else actor) or ""
    if not key or key not in auto:
        return {"ok": False, "error": "entry not found"}
    if not admin and not key.startswith(f"{actor}_"):
        return {"ok": False, "error": "not your UID"}
    entry = auto[key]
    if action == "pause":
        entry["paused"] = True
        if key not in data.setdefault("paused_uids", []):
            data["paused_uids"].append(key)
    elif action == "resume":
        entry["paused"] = False
        if key in data.get("paused_uids", []):
            data["paused_uids"].remove(key)
    elif action == "remove":
        auto.pop(key, None)
        if key in data.get("paused_uids", []):
            data["paused_uids"].remove(key)
    elif action == "extend":
        try:
            days = int(body.get("days") or 0)
            if days <= 0:
                raise ValueError
        except Exception:
            return {"ok": False, "error": "days must be a positive number"}
        try:
            existing = datetime.fromisoformat(entry["expiry_date"]).astimezone(store.IST)
        except Exception:
            existing = datetime.now(store.IST)
        entry["expiry_date"] = (existing + timedelta(days=days)).isoformat()
    elif action == "resetlikes":
        entry["total_likes"] = 0
        owner = str(entry.get("owner") or key.split("_", 1)[0])
        data.setdefault("total_likes", {}).setdefault(owner, {"count": 0, "days": 0})["count"] = 0
    else:
        return {"ok": False, "error": f"unknown action: {action}"}
    store.save_data(data)
    return {"ok": True, "action": action, "key": key}


async def api_like_all_accounts(request):
    s = _current_user(request)
    if not s:
        return _j({"ok": False, "error": "Not logged in"}, 401)
    rows = collect_all_accounts()
    return _j({"ok": True, "count": len(rows), "accounts": rows, "pool": account_store.summary()})


# ================================================================== admin routes
def _require_admin(request):
    s = _current_user(request)
    if not _is_admin(s):
        return None
    return s


async def api_admin_like_overview(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    data = store.load_data()
    now = datetime.now(store.IST)
    paused = set(data.get("paused_uids") or [])
    entries = []
    for key, e in (data.get("auto_like_uids") or {}).items():
        try:
            exp = datetime.fromisoformat(str(e.get("expiry_date"))).astimezone(store.IST)
        except Exception:
            exp = now
        entries.append({
            "key": key,
            "owner": str(e.get("owner") or key.split("_", 1)[0]),
            "uid": str(e.get("uid")),
            "region": e.get("region"),
            "expiry_date": str(e.get("expiry_date"))[:10],
            "paused": bool(e.get("paused") or key in paused),
            "expired": exp <= now,
            "last_run": e.get("last_run"),
            "total_likes": int(e.get("total_likes") or 0),
        })
    entries.sort(key=lambda r: (r["expired"], r["uid"]))
    settings = data.get("settings") or {}
    return _j({
        "ok": True,
        "engine": like_engine.stats(),
        "pool": account_store.summary(),
        "entries": entries,
        "settings": {
            "daily_like_time": settings.get("daily_like_time") or config.DAILY_LIKE_TIME,
            "default_limit": int(settings.get("default_limit") or 0),
            "limits": settings.get("limits") or {},
            "custom_message": data.get("custom_message") or "",
            "force_join_link": (data.get("force_join") or {}).get("link") or "",
            "force_join_chat": (data.get("force_join") or {}).get("chat") or "",
        },
        "api_stats": data.get("api_stats") or {},
        "logs": (data.get("like_log") or [])[:120],
        "last_job": _LAST_JOB,
        "guest_state": {k: v for k, v in _GEN_STATE.items() if k != "result"},
        "guest_result": _GEN_STATE.get("result"),
        "regions": VALID_REGIONS,
    })


async def api_admin_like_settings(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    if request.method == "GET":
        data = store.load_data()
        return _j({"ok": True, "settings": data.get("settings") or {}, "custom_message": data.get("custom_message") or "", "force_join": data.get("force_join") or {}})
    try:
        body = await request.json()
    except Exception:
        body = {}
    data = store.load_data()
    settings = data.setdefault("settings", {})
    if "daily_like_time" in body:
        raw = str(body.get("daily_like_time") or "").strip()
        try:
            hh, mm = [int(x) for x in raw.split(":")[:2]]
            if not (0 <= hh < 24 and 0 <= mm < 60):
                raise ValueError
            settings["daily_like_time"] = f"{hh:02d}:{mm:02d}"
        except Exception:
            return _j({"ok": False, "error": "daily_like_time must be HH:MM"}, 400)
    if "default_limit" in body:
        try:
            settings["default_limit"] = max(0, int(body.get("default_limit") or 0))
        except Exception:
            return _j({"ok": False, "error": "default_limit must be a number"}, 400)
    if "custom_message" in body:
        data["custom_message"] = str(body.get("custom_message") or "")
    if "limit_uid" in body and "limit_value" in body:
        luid = str(body.get("limit_uid") or "").strip()
        if luid:
            try:
                lval = max(0, int(body.get("limit_value") or 0))
            except Exception:
                return _j({"ok": False, "error": "limit_value must be a number"}, 400)
            limits = settings.setdefault("limits", {})
            if lval == 0:
                limits.pop(luid, None)
            else:
                limits[luid] = lval
    if "force_join_link" in body or "force_join_chat" in body:
        fj = data.setdefault("force_join", {})
        if "force_join_link" in body:
            fj["link"] = str(body.get("force_join_link") or "")
        if "force_join_chat" in body:
            fj["chat"] = str(body.get("force_join_chat") or "")
    store.save_data(data)
    return _j({"ok": True, "settings": settings, "custom_message": data.get("custom_message") or "", "force_join": data.get("force_join") or {}})


async def api_admin_like_autolike_add(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    uid = str(body.get("uid") or "").strip()
    region = _region_from(body.get("region") or "BD")
    owner = str(body.get("owner") or "admin").strip() or "admin"
    try:
        days = int(body.get("days") or 0)
    except Exception:
        days = 0
    if not uid.isdigit():
        return _j({"ok": False, "error": "uid must be numeric"}, 400)
    if days <= 0:
        return _j({"ok": False, "error": "days must be a positive number"}, 400)
    key = store.format_uid_key(owner, uid)
    data = store.load_data()
    expiry = (datetime.now(store.IST) + timedelta(days=days)).isoformat()
    auto = data.setdefault("auto_like_uids", {})
    if key in auto:
        try:
            existing = datetime.fromisoformat(auto[key]["expiry_date"]).astimezone(store.IST)
            expiry = (existing + timedelta(days=days)).isoformat()
        except Exception:
            pass
        auto[key]["expiry_date"] = expiry
        auto[key]["region"] = region
        action = "updated"
    else:
        auto[key] = {
            "uid": uid,
            "region": region,
            "expiry_date": expiry,
            "owner": owner,
            "paused": False,
            "last_run": None,
            "total_likes": 0,
        }
        action = "activated"
    if key in data.get("paused_uids", []):
        data["paused_uids"].remove(key)
    store.save_data(data)

    async def _first_like():
        try:
            res = await _in_exec(like_engine.like_uid, uid, region)
            _record_like_stats(owner, uid, res)
            _remember(_like_log_entry(res, "autolike_first", owner, uid, region))
        except Exception:
            pass

    try:
        asyncio.create_task(_first_like())
    except Exception:
        pass
    return _j({"ok": True, "action": action, "key": key, "uid": uid, "region": region, "days": days, "expiry_date": expiry[:10]})


async def api_admin_like_autolike_action(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    return _j(_autolike_action_core(body, "admin", True))


async def api_admin_like_run(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    if _JOB_LOCK.locked():
        return _j({"ok": False, "error": "daily job is already running"}, 409)
    try:
        asyncio.create_task(_in_exec(run_daily_job_sync, "manual"))
    except Exception as exc:
        return _j({"ok": False, "error": str(exc)}, 500)
    return _j({"ok": True, "started": True, "message": "Daily auto-like job started"})


async def api_admin_like_logs(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    data = store.load_data()
    return _j({"ok": True, "logs": (data.get("like_log") or [])[:200], "last_job": _LAST_JOB})


async def api_admin_like_accounts(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    region = _region_from(request.query.get("region") or "BD")
    rows = account_store.list_accounts(region)
    return _j({
        "ok": True,
        "region": region,
        "family": account_store.family_of(region),
        "file": account_store.file_name(region),
        "count": len(rows),
        "all": account_store.summary(),
        "accounts": rows,
        "created": collect_all_accounts() if request.query.get("all") == "1" else [],
    })


async def api_admin_like_accounts_add(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    region = _region_from(body.get("region") or "BD")
    entries: List[Any] = []
    if body.get("text"):
        entries.extend(account_store.parse_bulk_text(str(body["text"])))
    if isinstance(body.get("accounts"), list):
        entries.extend(body["accounts"])
    for k in ("uid", "uid1"):
        if body.get(k):
            entries.append({"uid": body.get(k), "password": body.get("password") or body.get("pass") or ""})
            break
    if not entries:
        return _j({"ok": False, "error": "send text (uid:password lines) or accounts array"}, 400)
    result = await _in_exec(account_store.add_accounts, region, entries, "web_admin")
    return _j({"ok": result["added"] > 0, "region": region, **result, "total": account_store.count(region)})


async def api_admin_like_accounts_upload(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    reader = await request.multipart()
    region_raw = request.query.get("region") or "BD"
    entries: List[Any] = []
    seen_file = False
    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "region":
            region_raw = (await part.text()).strip() or region_raw
        elif part.name == "file":
            seen_file = True
            raw = (await part.read()).decode("utf-8", errors="ignore")
            entries.extend(account_store.parse_bulk_text(raw))
    if not seen_file:
        return _j({"ok": False, "error": "file field required"}, 400)
    if not entries:
        return _j({"ok": False, "error": "no valid uid:password lines found"}, 400)
    region = _region_from(region_raw)
    result = await _in_exec(account_store.add_accounts, region, entries, "web_upload")
    return _j({"ok": result["added"] > 0, "region": region, **result, "total": account_store.count(region)})


async def api_admin_like_accounts_remove(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    uid = str(body.get("uid") or "").strip()
    if not uid:
        return _j({"ok": False, "error": "uid required"}, 400)
    region = _region_from(body.get("region") or "BD")
    removed = account_store.remove_account(region, uid)
    return _j({"ok": removed, "region": region, "uid": uid, "total": account_store.count(region),
               "error": None if removed else "uid not found in this region file"})


async def api_admin_like_accounts_download(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    region = _region_from(request.query.get("region") or "BD")
    path = account_store.file_path(region)
    if not path.exists():
        return _j({"ok": False, "error": "file not found"}, 404)
    resp = web.Response(body=path.read_bytes(), content_type="text/plain", charset="utf-8")
    resp.headers["Content-Disposition"] = f'attachment; filename="{path.name}"'
    return resp


async def api_admin_like_guest(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    if _GEN_STATE.get("active"):
        return _j({"ok": False, "error": "another guest generation is already running"}, 409)
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        count = max(1, min(50, int(body.get("count") or 1)))
    except Exception:
        return _j({"ok": False, "error": "count must be a number"}, 400)
    region = _region_from(body.get("region") or "BD")
    prefix = str(body.get("prefix") or "Bad")
    active = bool(body.get("active", True))
    _GEN_STATE.update({"active": True, "region": region, "total": count, "created": 0, "log": [], "started_at": time.time(), "result": None})

    def _worker():
        def _cb(msg: str) -> None:
            _GEN_STATE["log"].append(str(msg))
            if len(_GEN_STATE["log"]) > 80:
                del _GEN_STATE["log"][: len(_GEN_STATE["log"]) - 80]
            try:
                if "created" in str(msg).lower() or "[OK]" in str(msg):
                    _GEN_STATE["created"] = min(count, int(_GEN_STATE.get("created") or 0) + 1)
            except Exception:
                pass
        try:
            res = guest_addon.generate(count=count, region=region, prefix=prefix, active=active, callback=_cb)
            _GEN_STATE["result"] = res
            _GEN_STATE["created"] = int((res or {}).get("created") or 0)
        except Exception as exc:
            _GEN_STATE["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "created": 0}
        finally:
            _GEN_STATE["active"] = False

    try:
        asyncio.create_task(_in_exec(_worker))
    except Exception as exc:
        _GEN_STATE["active"] = False
        return _j({"ok": False, "error": str(exc)}, 500)
    return _j({"ok": True, "started": True, "region": region, "count": count})


async def api_admin_like_guest_status(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    return _j({"ok": True, "state": {k: v for k, v in _GEN_STATE.items() if k != "result"}, "result": _GEN_STATE.get("result")})


async def api_admin_like_tokens(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    region = _region_from(body.get("region") or "BD")
    rows = account_store.list_accounts(region)
    if not rows:
        return _j({"ok": False, "error": f"no accounts for {region}"}, 404)
    sem = asyncio.Semaphore(10)
    ok = 0

    async def _one(acc):
        nonlocal ok
        async with sem:
            info = await like_engine.generate_jwt_token(acc["uid"], acc["password"], region)
            if info:
                info["_ts"] = time.time()
                with like_engine.STATE.lock:
                    like_engine.STATE.tokens[acc["uid"]] = info
                ok += 1

    await asyncio.gather(*[_one(a) for a in rows], return_exceptions=True)
    try:
        like_engine._save_token_cache()
    except Exception:
        pass
    return _j({"ok": ok > 0, "region": region, "total": len(rows), "tokens": ok, "failed": len(rows) - ok})


async def api_admin_like_reset(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    like_engine.reset_cache()
    return _j({"ok": True, "message": "caches cleared"})


async def api_admin_like_backup(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    data = store.load_data()
    raw = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    resp = web.Response(body=raw, content_type="application/json")
    resp.headers["Content-Disposition"] = 'attachment; filename="autolike_data.json"'
    return resp


async def api_admin_like_restore(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    raw = None
    ctype = request.content_type or ""
    if "multipart" in ctype:
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "file":
                raw = await part.read()
                break
    else:
        raw = await request.read()
    if not raw:
        return _j({"ok": False, "error": "backup file required"}, 400)
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception as exc:
        return _j({"ok": False, "error": f"invalid backup json: {exc}"}, 400)
    store.save_data(data)
    return _j({"ok": True, "message": "data restored"})


async def api_admin_like_broadcast(request):
    if not _require_admin(request):
        return _j({"ok": False, "error": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    title = str(body.get("title") or "Notice").strip() or "Notice"
    message = str(body.get("message") or "").strip()
    if not message:
        return _j({"ok": False, "error": "message required"}, 400)
    creator = _CTX.get("create_notice")
    if not creator:
        return _j({"ok": False, "error": "notices unavailable"}, 500)
    res = creator(title, message)
    return _j({"ok": True, "notice": res})


# ------------------------------------------------------------------ routes
def add_routes(app: web.Application) -> None:
    app.router.add_get("/api/like/stats", api_like_stats)
    app.router.add_get("/api/like/check", api_like_check)
    app.router.add_post("/api/like/send", api_like_send)
    app.router.add_get("/api/like/my", api_like_my)
    app.router.add_post("/api/like/autolike/add", api_like_autolike_add)
    app.router.add_post("/api/like/autolike/action", api_like_autolike_action)
    app.router.add_get("/api/like/all_accounts", api_like_all_accounts)

    app.router.add_get("/api/admin/like/overview", api_admin_like_overview)
    app.router.add_get("/api/admin/like/settings", api_admin_like_settings)
    app.router.add_post("/api/admin/like/settings", api_admin_like_settings)
    app.router.add_post("/api/admin/like/autolike/add", api_admin_like_autolike_add)
    app.router.add_post("/api/admin/like/autolike/action", api_admin_like_autolike_action)
    app.router.add_post("/api/admin/like/run", api_admin_like_run)
    app.router.add_get("/api/admin/like/logs", api_admin_like_logs)
    app.router.add_get("/api/admin/like/accounts", api_admin_like_accounts)
    app.router.add_post("/api/admin/like/accounts/add", api_admin_like_accounts_add)
    app.router.add_post("/api/admin/like/accounts/upload", api_admin_like_accounts_upload)
    app.router.add_post("/api/admin/like/accounts/remove", api_admin_like_accounts_remove)
    app.router.add_get("/api/admin/like/accounts/download", api_admin_like_accounts_download)
    app.router.add_post("/api/admin/like/guest", api_admin_like_guest)
    app.router.add_get("/api/admin/like/guest/status", api_admin_like_guest_status)
    app.router.add_post("/api/admin/like/tokens", api_admin_like_tokens)
    app.router.add_post("/api/admin/like/reset", api_admin_like_reset)
    app.router.add_get("/api/admin/like/backup", api_admin_like_backup)
    app.router.add_post("/api/admin/like/restore", api_admin_like_restore)
    app.router.add_post("/api/admin/like/broadcast", api_admin_like_broadcast)
