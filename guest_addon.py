# -*- coding: utf-8 -*-
"""
Guest account generator -> text file.

Wraps guest_generator.AccountGenerator (from the Fflike project) so every
freshly created guest account is appended to the right
accounts/account_<family>.txt in `uid:password` form, deduped.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import account_store
import config
import guest_generator

log = logging.getLogger("ff.guest")
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    log.addHandler(handler)
    log.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))
    log.propagate = False

# keep the generator in sync with the merged project versions
guest_generator.Config.RELEASE_VER = config.OB_VERSION
guest_generator.Config.GAME_VERSION = config.GAME_VERSION
guest_generator.Config.GAME_VERSION_CODE = config.GAME_VERSION_CODE

_RUN_LOCK = threading.Lock()
LAST_RUN: Dict[str, Any] = {}


def generate(
    count: int = 1,
    region: str = "BD",
    prefix: str = "JXE",
    active: bool = True,
    callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Create `count` guest accounts and store them in the region txt file."""
    count = max(1, min(int(count), config.MAX_GEN_PER_REQUEST))
    region = account_store.normalize_region(region)
    lines: List[str] = []

    def _cb(msg: str) -> None:
        lines.append(str(msg))
        log.info("%s", msg)
        if callback:
            try:
                callback(msg)
            except Exception:
                pass

    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "another generation is already running", "created": 0, "accounts": []}
    started = time.time()
    try:
        results = guest_generator.AccountGenerator.generate_batch(
            count=count,
            region=region,
            prefix=prefix or "JXE",
            active_mode=bool(active),
            callback=_cb,
        ) or []
    except Exception as exc:
        log.exception("guest generation failed")
        results = []
        _cb(f"[ERR] {type(exc).__name__}: {exc}")
    finally:
        _RUN_LOCK.release()

    entries = [
        {"uid": str(r.get("uid")), "password": str(r.get("password"))}
        for r in results
        if r.get("uid") and r.get("password")
    ]
    store_result = account_store.add_accounts(region, entries, source="guest") if entries else {
        "added": 0, "duplicate": 0, "invalid": 0, "file": str(account_store.file_path(region))
    }

    payload = {
        "ok": bool(entries),
        "requested": count,
        "created": len(entries),
        "added_to_txt": store_result.get("added", 0),
        "duplicate": store_result.get("duplicate", 0),
        "region": region,
        "file": store_result.get("file"),
        "elapsed": round(time.time() - started, 1),
        "accounts": entries,
        "log": lines[-40:],
    }
    if not entries:
        payload["error"] = "no account created — Garena register/grant/major-login failed (retry, or region blocked)"
    LAST_RUN.update(payload)
    try:
        import autolike_web
        if entries:
            autolike_web._push_live("guest", {"region": region, "count": len(entries), "action": "generated",
                                              "text": f"[GUEST] +{len(entries)} {region} guest account(s)"})
    except Exception:
        pass
    return payload


def progress() -> Dict[str, Any]:
    return dict(LAST_RUN)
