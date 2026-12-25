# -*- coding: utf-8 -*-
"""
Free Fire (OB56) like engine.

Merged + fixed from the two uploaded projects:
  * FflikeBd  -> JWT handling, AES payload, /LikeProfile call, player lookup
  * Fflike     -> OB56 version constants, account-file handling

Flow for one like request:
  1. read accounts for the region from the txt store
  2. grab a working JWT (race a few accounts, cache the winner)
  3. GET player profile  -> likes before
  4. POST /LikeProfile once per account (concurrent, bounded)
  5. GET player profile again -> likes after (small retry window)
  6. return a result dict

Everything network-facing can be mocked for the self-test.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import random
import re
import threading
import time
import urllib.parse
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp
import requests
import urllib3
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from google.protobuf.json_format import MessageToJson

import account_store
import config
import uid_generator_pb2
import like_count_pb2
import like_pb2  # noqa: F401  (kept for compatibility with the original project)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

log = logging.getLogger("ff.like")
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    log.addHandler(handler)
    log.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))
    log.propagate = False

# ------------------------------------------------------------------ regions
REGION_TO_SERVER = {
    "BD": "https://clientbp.ppmainecoonghj.com",
    "IND": "https://clientbp.freefireind.in",
    "ID": "https://clientbp.ppmainecoonghj.com",
    "ME": "https://clientbp.ppmainecoonghj.com",
    "PK": "https://clientbp.ppmainecoonghj.com",
    "RU": "https://clientbp.ppmainecoonghj.com",
    "BR": "https://client.us.freefiremobile.com",
    "US": "https://client.us.freefiremobile.com",
    "SAC": "https://client.us.freefiremobile.com",
    "NA": "https://client.us.freefiremobile.com",
}
REGION_FAMILY = {
    "BD": "BD", "ID": "BD", "ME": "BD", "PK": "BD", "RU": "BD",
    "IND": "IND",
    "BR": "US", "US": "US", "SAC": "US", "NA": "US",
}
VALID_REGIONS = sorted(REGION_TO_SERVER.keys())

UA = "Dalvik/2.1.0 (Linux; U; Android 9; ASUS_Z01QD Build/PI)"


# ------------------------------------------------------------------ state
class _State:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.tokens: Dict[str, Dict[str, Any]] = {}      # uid -> token info
        self.liked: Dict[str, set] = defaultdict(set)     # target uid -> {acc uid}
        self.failed: Dict[str, float] = {}                # acc uid -> ts
        self.cooldown: Dict[str, float] = {}              # acc uid -> until ts (daily like limit hit)
        self.stats = {"requests": 0, "ok": 0, "fail": 0, "likes_sent": 0}


STATE = _State()
_TOKEN_FILE = Path(config.DATA_DIR) / "token_cache.json"


def _load_token_cache() -> None:
    try:
        if _TOKEN_FILE.exists():
            raw = json.loads(_TOKEN_FILE.read_text(encoding="utf-8"))
            now = time.time()
            for uid, info in raw.items():
                if isinstance(info, dict) and now - float(info.get("_ts", 0)) < config.TOKEN_MAX_AGE:
                    STATE.tokens[uid] = info
    except Exception:
        pass


def _save_token_cache() -> None:
    try:
        _TOKEN_FILE.write_text(json.dumps(STATE.tokens, indent=0), encoding="utf-8")
    except Exception:
        pass


_load_token_cache()


def reset_cache() -> None:
    with STATE.lock:
        STATE.tokens.clear()
        STATE.liked.clear()
        STATE.failed.clear()
        STATE.cooldown.clear()
        STATE.stats = {"requests": 0, "ok": 0, "fail": 0, "likes_sent": 0}
    _save_token_cache()


# ------------------------------------------------------------------ helpers
def _extract_jwt_claim(token: str, claim: str) -> Optional[Any]:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8", errors="ignore")).get(claim)
    except Exception:
        return None


def _extract_release_version(info: Dict[str, Any]) -> str:
    v = str(info.get("version") or "")
    if "OB" in v:
        m = re.search(r"OB\d+", v)
        if m:
            return m.group(0)
    claim = _extract_jwt_claim(str(info.get("token") or ""), "release_version")
    return str(claim) if claim else config.OB_VERSION


def resolve_server_url(info: Dict[str, Any], fallback_region: str = "BD") -> str:
    if info.get("server_url"):
        return str(info["server_url"]).rstrip("/")
    lock = str(info.get("lock_region") or fallback_region).upper()
    return REGION_TO_SERVER.get(lock, REGION_TO_SERVER["BD"]).rstrip("/")


def region_matches(token_lock: str, requested: str) -> bool:
    a = REGION_FAMILY.get(str(token_lock or "").upper())
    b = REGION_FAMILY.get(str(requested or "").upper())
    if a is None or b is None:
        return str(token_lock or "").upper() == str(requested or "").upper()
    return a == b


def encrypt_message(plaintext: bytes) -> str:
    cipher = AES.new(b"4>!?DMF*4U+:T$.4", AES.MODE_CBC, b"tru1*eN!tIC.b}j~")
    return binascii.hexlify(cipher.encrypt(pad(plaintext, AES.block_size))).decode("utf-8")


def enc(uid: Any) -> str:
    """AES payload for /LikeProfile and /GetPlayerPersonalShow."""
    msg = uid_generator_pb2.uid_generator()
    msg.krishna_ = int(uid)
    msg.teamXdarks = 1
    return encrypt_message(msg.SerializeToString())


def like_payload(uid: Any, region: str) -> bytes:
    msg = like_pb2.like()
    msg.uid = int(uid)
    msg.region = str(region)
    return msg.SerializeToString()


def _headers(token: str, release_version: str) -> Dict[str, str]:
    return {
        "User-Agent": UA,
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-GA": "v1 1",
        "X-Unova": "1",
        "ReleaseVersion": release_version,
    }


def _run(coro):
    """Run a coroutine from sync code, even if a loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    box: Dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except Exception as exc:  # pragma: no cover
            box["error"] = exc

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


# ------------------------------------------------------------------ jwt
async def generate_jwt_token(uid: str, password: str, region: str = "BD") -> Optional[Dict[str, Any]]:
    encoded_password = urllib.parse.quote(str(password))
    last_err = "no endpoint configured"
    for base in config.JWT_API_URLS:
        url = f"{base}?uid={urllib.parse.quote(str(uid))}&password={encoded_password}"
        try:
            timeout = aiohttp.ClientTimeout(total=config.JWT_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, ssl=None if config.SSL_VERIFY else False) as response:
                    if response.status != 200:
                        last_err = f"HTTP {response.status}: {(await response.text())[:120]!r}"
                        continue
                    data = await response.json(content_type=None)
            if not isinstance(data, dict) or not data.get("token"):
                last_err = f"bad response: {str(data)[:120]}"
                continue

            tok = str(data["token"])
            lock_region = (
                data.get("lock_region")
                or _extract_jwt_claim(tok, "lock_region")
                or _extract_jwt_claim(tok, "region")
                or _extract_jwt_claim(tok, "lockRegion")
                or region
            )
            version = (
                data.get("version")
                or _extract_jwt_claim(tok, "release_version")
                or _extract_jwt_claim(tok, "releaseVersion")
                or f"{config.APP_VERSION} ({config.OB_VERSION})"
            )
            server_url = data.get("server_url") or REGION_TO_SERVER.get(
                str(lock_region).upper(), REGION_TO_SERVER.get(str(region).upper(), REGION_TO_SERVER["BD"])
            )
            return {
                "token": tok,
                "server_url": str(server_url),
                "lock_region": str(lock_region).upper(),
                "version": str(version),
                "real_uid": str(data.get("real_uid") or data.get("account_id") or ""),
            }
        except Exception as exc:
            last_err = str(exc)[:160]
    log.warning("JWT fail uid=%s region=%s err=%s", uid, region, last_err)
    return None


async def get_valid_token(uid: str, password: str, region: str = "BD") -> Optional[Dict[str, Any]]:
    now = time.time()
    with STATE.lock:
        cached = STATE.tokens.get(uid)
    if cached and now - float(cached.get("_ts", 0)) < config.TOKEN_MAX_AGE:
        return cached

    fresh = await generate_jwt_token(uid, password, region)
    if fresh:
        fresh["_ts"] = now
        with STATE.lock:
            STATE.tokens[uid] = fresh
        _save_token_cache()
        return fresh
    return cached


async def acquire_working_token(
    accounts: Sequence[Dict[str, str]], region: str, max_parallel: int = 20
) -> Optional[Tuple[Dict[str, str], Dict[str, Any]]]:
    """Race a handful of accounts and return the first one whose JWT is valid."""
    if not accounts:
        return None
    now = time.time()
    with STATE.lock:
        candidates = [
            a for a in accounts
            if a["uid"] not in STATE.failed or now - STATE.failed[a["uid"]] >= config.FAILED_TTL
        ]
    if not candidates:
        candidates = list(accounts)

    found: Dict[str, Any] = {"acc": None, "info": None}
    done = asyncio.Event()
    sem = asyncio.Semaphore(max(1, max_parallel))

    async def worker(acc: Dict[str, str]) -> None:
        async with sem:
            if done.is_set():
                return
            info = await get_valid_token(acc["uid"], acc["password"], region)
            if info and info.get("token"):
                if not region_matches(info.get("lock_region"), region):
                    log.info("region mismatch acc=%s lock=%s req=%s", acc["uid"], info.get("lock_region"), region)
                    return
                if found["acc"] is None:
                    found["acc"], found["info"] = acc, info
                    done.set()
            else:
                with STATE.lock:
                    STATE.failed[acc["uid"]] = time.time()

    # Try the pool in rounds: if a batch of accounts all fail their JWT, the
    # next batch is tried instead of giving up on the whole request.
    chunk_size = max(1, config.TOKEN_RACE_LIMIT)
    rounds = max(1, config.TOKEN_ROUNDS)
    pool = list(candidates)

    for round_no in range(rounds):
        if found["acc"] is not None or not pool:
            break
        batch, pool = pool[:chunk_size], pool[chunk_size:]
        tasks = [asyncio.create_task(worker(a)) for a in batch]
        deadline = time.time() + max(1, config.TOKEN_RACE_TIMEOUT)
        pending = list(tasks)
        try:
            while pending and found["acc"] is None:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                done_tasks, pending = await asyncio.wait(
                    pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done_tasks:
                    if not task.cancelled():
                        task.exception()  # consume, keep the loop quiet
                if not pending:
                    break  # every worker finished without a hit -> next round
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    if found["acc"]:
        return found["acc"], found["info"]
    return None


# ------------------------------------------------------------------ player info
def get_player_info(encrypted_uid: str, server_url: str, token: str, release_version: str) -> Optional[Dict[str, Any]]:
    url = f"{server_url.rstrip('/')}/GetPlayerPersonalShow"
    try:
        resp = requests.post(
            url,
            data=bytes.fromhex(encrypted_uid),
            headers=_headers(token, release_version),
            verify=config.SSL_VERIFY,
            timeout=15,
        )
    except Exception as exc:
        log.warning("player info error: %s", exc)
        return None
    if resp.status_code != 200:
        log.info("player info HTTP %s body=%r", resp.status_code, resp.content[:120])
        return None
    try:
        parsed = like_count_pb2.Info()
        parsed.ParseFromString(resp.content)
        data = json.loads(MessageToJson(parsed))
        info = data.get("AccountInfo") or data.get("accountInfo") or {}
        return {
            "uid": int(info.get("UID") or info.get("uid") or 0),
            "nickname": str(info.get("PlayerNickname") or info.get("playerNickname") or ""),
            "likes": int(info.get("Likes") or info.get("likes") or 0),
            "level": int(info.get("Level") or info.get("level") or 0),
            "exp": int(info.get("Exp") or info.get("exp") or 0),
            "region": str(info.get("Region") or ""),
        }
    except Exception as exc:
        log.warning("player info parse error: %s", exc)
        return None


# ------------------------------------------------------------------ like calls
async def send_like(encrypted_uid: str, token: str, like_url: str, release_version: str,
                    account_uid: str = "?") -> int:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                like_url,
                data=bytes.fromhex(encrypted_uid),
                headers=_headers(token, release_version),
                timeout=aiohttp.ClientTimeout(total=8),
                ssl=None if config.SSL_VERIFY else False,
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    log.info("LIKE-FAIL acc=%s HTTP %s %r", account_uid, resp.status, body[:100])
                return resp.status
    except Exception as exc:
        log.info("LIKE-ERR acc=%s %s", account_uid, exc)
        return 500


async def _process_account(target_uid: str, encrypted_uid: str, account: Dict[str, str], like_url: str,
                           sem: asyncio.Semaphore, region: str, release_version: str) -> Tuple[int, str]:
    async with sem:
        now = time.time()
        with STATE.lock:
            failed_at = STATE.failed.get(account["uid"])
            cooled = float(STATE.cooldown.get(account["uid"], 0) or 0)
        if failed_at and now - failed_at < config.FAILED_TTL:
            return 499, account["uid"]
        if cooled and now < cooled:
            return 499, account["uid"]

        info = await get_valid_token(account["uid"], account["password"], region)
        if not info:
            with STATE.lock:
                STATE.failed[account["uid"]] = time.time()
            return 500, account["uid"]

        status = await send_like(encrypted_uid, info["token"], like_url, release_version, account["uid"])
        if status == 200:
            with STATE.lock:
                STATE.liked[target_uid].add(account["uid"])
        elif status == 400:
            # daily like limit / rejected account -> park it and use the next one
            with STATE.lock:
                STATE.cooldown[account["uid"]] = now + max(60, config.DAILY_LIMIT_TTL)
        elif status in (401, 403):
            with STATE.lock:
                STATE.tokens.pop(account["uid"], None)
                STATE.failed[account["uid"]] = now
        return status, account["uid"]


async def send_all_likes(target_uid: str, region: str, like_url: str, release_version: str,
                         accounts: Sequence[Dict[str, str]],
                         total_timeout: Optional[int] = None) -> Dict[str, Any]:
    total_timeout = total_timeout or config.LIKE_TOTAL_TIMEOUT
    if not accounts:
        return {"success": 0, "failed": 0, "skipped": 0, "total": 0, "already_liked": 0, "fresh_used": 0}

    encrypted_uid = enc(target_uid)
    with STATE.lock:
        already = set(STATE.liked.get(target_uid, set()))
        now = time.time()
        fresh = [
            a for a in accounts
            if a["uid"] not in already
            and (a["uid"] not in STATE.failed or now - STATE.failed[a["uid"]] >= config.FAILED_TTL)
            and float(STATE.cooldown.get(a["uid"], 0) or 0) <= now
        ]

    if not fresh:
        return {"success": 0, "failed": 0, "skipped": 0, "total": len(accounts),
                "already_liked": len(already), "fresh_used": 0}

    with STATE.lock:
        cached_first = [a for a in fresh if a["uid"] in STATE.tokens]
    rest = [a for a in fresh if a["uid"] not in STATE.tokens]
    random.shuffle(rest)
    queue = (cached_first + rest)[: config.LIKE_MAX_ACCOUNTS]

    sem = asyncio.Semaphore(max(1, config.LIKE_CONCURRENCY))
    tasks = [
        asyncio.create_task(_process_account(target_uid, encrypted_uid, acc, like_url, sem, region, release_version))
        for acc in queue
    ]

    results: List[Tuple[int, str]] = []
    deadline = time.time() + max(5, total_timeout)
    try:
        while tasks:
            remaining = deadline - time.time()
            if remaining <= 0:
                log.warning("like timeout %.0fs — cancelling %d", total_timeout, len(tasks))
                break
            done, pending = await asyncio.wait(tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            tasks = list(pending)
            for task in done:
                if task.cancelled():
                    continue
                try:
                    res = task.result()
                    if isinstance(res, tuple):
                        results.append(res)
                except Exception:
                    pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    counts = defaultdict(int)
    for status, _uid in results:
        counts[status] += 1

    return {
        "success": counts.get(200, 0),
        "failed": sum(v for k, v in counts.items() if k not in (200, 499, 498)),
        "skipped": counts.get(499, 0),
        "region_mismatch": counts.get(498, 0),
        "status_counts": {str(k): v for k, v in counts.items()},
        "total": len(accounts),
        "already_liked": len(already),
        "fresh_used": len(results),
    }


# ------------------------------------------------------------------ public API
def check_account(uid: Any, region: str = "BD") -> Dict[str, Any]:
    region = account_store.normalize_region(region)
    if region not in VALID_REGIONS:
        return {"status": 0, "error": f"invalid region, use one of {VALID_REGIONS}"}
    accounts = account_store.list_accounts(region)
    if not accounts:
        return {"status": 0, "error": f"no accounts in {account_store.file_path(region).name}"}

    picked = _run(acquire_working_token(accounts, region))
    if not picked:
        return {"status": 0, "error": "no working account (all JWTs failed) — check passwords / region"}

    _acc, info = picked
    server_url = resolve_server_url(info, region)
    release = _extract_release_version(info)
    profile = get_player_info(enc(uid), server_url, info["token"], release)
    if not profile:
        return {"status": 0, "error": "player not found on this region"}

    profile["status"] = 1
    profile["server_url"] = server_url
    return profile


def like_uid(uid: Any, region: str = "BD", accounts: Optional[Sequence[Dict[str, str]]] = None,
             verify: bool = True, total_timeout: Optional[int] = None) -> Dict[str, Any]:
    """
    Send likes to `uid` from every account available for `region`.

    Returns a dict shaped like the original /like response for compatibility:
      {LikesGivenByAPI, LikesbeforeCommand, LikesafterCommand, PlayerNickname, UID,
       status, plus engine stats}
    """
    region = account_store.normalize_region(region)
    if region not in VALID_REGIONS:
        return {"status": 0, "error": f"invalid region, use one of {VALID_REGIONS}"}
    try:
        uid_int = int(str(uid).strip())
    except Exception:
        return {"status": 0, "error": "uid must be numeric"}
    if uid_int <= 0:
        return {"status": 0, "error": "uid must be positive"}

    accounts = list(accounts) if accounts else account_store.list_accounts(region)
    if not accounts:
        return {
            "status": 0,
            "error": f"no accounts for {region} — add some to {account_store.file_path(region).name}",
        }

    with STATE.lock:
        STATE.stats["requests"] += 1

    t0 = time.time()
    picked = _run(acquire_working_token(accounts, region))
    if not picked:
        with STATE.lock:
            STATE.stats["fail"] += 1
        return {"status": 0, "error": "no working account for this region (JWT failed for all)"}

    _acc, info = picked
    server_url = resolve_server_url(info, region)
    release = _extract_release_version(info)
    encrypted_uid = enc(uid_int)

    profile_before = get_player_info(encrypted_uid, server_url, info["token"], release)
    if profile_before is None:
        with STATE.lock:
            STATE.stats["fail"] += 1
        return {"status": 0, "error": "invalid UID or wrong region"}

    like_url = f"{server_url}/LikeProfile"
    send_stats = _run(
        send_all_likes(str(uid_int), region, like_url, release, accounts, total_timeout)
    )

    after = profile_before
    if verify:
        for attempt in range(max(1, config.VERIFY_ATTEMPTS)):
            after = get_player_info(encrypted_uid, server_url, info["token"], release) or after
            if after["likes"] > profile_before["likes"]:
                break
            if attempt < config.VERIFY_ATTEMPTS - 1:
                time.sleep(max(0, config.VERIFY_DELAY))

    given = after["likes"] - profile_before["likes"]
    with STATE.lock:
        if given > 0:
            STATE.stats["ok"] += 1
            STATE.stats["likes_sent"] += given
        else:
            STATE.stats["fail"] += 1

    result = {
        "status": 1 if given > 0 else 2,
        "UID": after.get("uid") or uid_int,
        "PlayerNickname": after.get("nickname", ""),
        "PlayerLevel": after.get("level", 0),
        "PlayerRegion": after.get("region") or region,
        "LikesbeforeCommand": profile_before["likes"],
        "LikesafterCommand": after["likes"],
        "LikesGivenByAPI": given,
        "region": region,
        "server_url": server_url,
        "release_version": release,
        "accounts_available": len(accounts),
        "accounts_used": send_stats.get("fresh_used", 0),
        "accounts_ok": send_stats.get("success", 0),
        "accounts_failed": send_stats.get("failed", 0),
        "accounts_skipped": send_stats.get("skipped", 0),
        "elapsed": round(time.time() - t0, 1),
    }
    if given <= 0:
        result["error"] = "no like registered — accounts may be region-locked / already used / dead"
    return result


def stats() -> Dict[str, Any]:
    with STATE.lock:
        return {
            **STATE.stats,
            "cached_tokens": len(STATE.tokens),
            "failed_accounts": len(STATE.failed),
            "tracked_targets": len(STATE.liked),
            "accounts": account_store.summary(),
        }
