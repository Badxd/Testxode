import sys
import asyncio
import httpx
import random
import json
import socket
import struct
import time
import os
import uuid
import itertools
import base64
import math
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any
from urllib.parse import urlparse

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from google_play_scraper import app as play_scraper
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from protobuf_decoder.protobuf_decoder import Parser
from message_ids import MESSAGE_ID_TO_NAME
import thunderFF_pb2

from google.protobuf import json_format
from google.protobuf import descriptor as _descriptor
from google.protobuf import descriptor_pool as _descriptor_pool
from google.protobuf import symbol_database as _symbol_database
from google.protobuf.internal import builder as _builder
from google.protobuf.message import Message

import panel_stub as _panel
from panel_stub import bot_state

# ---- real BR UDP engine (br_engine.py, same folder) ----
# All gameplay (20000/20001 sync, movement, match-end, glory) lives there.
import br_engine
br_engine.set_bot_state(bot_state)      # engine reports status/pause/matches into our panel
br_engine.ENABLE_UDP_SHARDING = False   # keep matches in-process (no forking the bot)
# Solo BR: squad forming made the loop sit in "creating team / waiting for peers"
# and never reach the match, and it also burns the queue slot.
br_engine.TEAM_MODE = False
br_engine.TEAM_SIZE = 1
br_engine.TEAM_BOTS = 1
# One live match per account -> no second StartMatch while match #1 is still running.
br_engine.MAX_CONCURRENT_MATCHES = 1
br_engine.SAFE_PLAY_MODE = True
br_engine.MOVEMENT_PATTERN = "circle"
br_engine.ENABLE_LEGACY_ANTI_AFK_FIRE = False

# ==================== TELEGRAM BOT ====================
from telebot.async_telebot import AsyncTeleBot
from telebot.types import BotCommand

def _load_env_file(path: str):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

_load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
API_ID = os.environ.get("API_ID", "")
API_HASH = os.environ.get("API_HASH", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "0") or 0)

if not BOT_TOKEN:
    print("[FATAL] BOT_TOKEN missing in .env")
    sys.exit(1)
if not OWNER_ID:
    print("[FATAL] OWNER_ID missing in .env")
    sys.exit(1)

tb = AsyncTeleBot(BOT_TOKEN)

def _owner_only(func):
    async def wrapper(message, *args, **kwargs):
        if message.from_user.id != OWNER_ID:
            try:
                await tb.reply_to(message, "⛔ Owner only.")
            except Exception:
                pass
            return
        await func(message, *args, **kwargs)
    return wrapper

# ==================== GUEST GENERATOR ====================
try:
    from guest_generator import (
        build_login_and_data_payloads,
        GarenaClient,
        fetch_version_config,
        canonical_region,
        registration_lang,
        REGIONAL_IPS,
        Config as GGConfig,
        AccountGenerator,
    )
    _HAS_GUEST_GEN = True
except ImportError as e:
    print(f"[!] guest_generator.py not found: {e}. Copy guest_generator.py to this folder.")
    _HAS_GUEST_GEN = False

# ==================== CONFIG ====================
WEB_HOST = "0.0.0.0"
WEB_PORT = int(os.environ.get("PORT", 20335))
OB_VERSION = "OB56"
CLIENT_VERSION = "1.135.3"
CLIENT_VERSION_CODE = "2019121489"

LOGIN_URL = "https://loginbp.ppmainecoonghj.com/"
OAUTH_URL = "https://100067.connect.garena.com/api/v2/oauth/guest/token:grant"

REGIONAL_CLIENTS = {
    "BD": "https://clientbp.ppmainecoonghj.com",
    "IND": "https://clientbp.freefireind.in",
    "BR": "https://client.us.freefiremobile.com",
    "NA": "https://client.us.freefiremobile.com",
    "US": "https://client.us.freefiremobile.com",
    "SAC": "https://client.us.freefiremobile.com",
    "ME": "https://clientbp.ggblueshark.com",
    "VN": "https://client.vn.freefiremobile.com",
    "PK": "https://client.pk.freefiremobile.com",
    "SG": "https://client.sg.freefiremobile.com",
    "ID": "https://client.id.freefiremobile.com",
    "RU": "https://client.ru.freefiremobile.com",
    "TH": "https://client.th.freefiremobile.com",
    "TW": "https://client.tw.freefiremobile.com",
    "EU": "https://client.eu.freefiremobile.com",
    "default": "https://clientbp.ppmainecoonghj.com",
}

MONGO_URI = os.environ.get("MONGO_URI", "mongodb://127.0.0.1:27017")
MONGO_DB = os.environ.get("MONGO_DB", "fflevel")
ACCOUNTS_FILE = "accounts.json"
TOKEN_CACHE_FILE = "token_cache.json"
DEVICES_FILE = "devices.json"
GLORY_FILE = "glory.json"
TOKEN_CACHE_TTL = 1200

# ==================== ANTI-BAN TIMING ====================
START_MATCH_INTERVAL = 120.0
NEW_MATCH_DELAY = 15.0
MAX_MATCH_DURATION = 900
MATCH_IDLE_TIMEOUT = 30.0
MAX_CONSECUTIVE_PARSE_FAILURES = 5.0
NON_MATCH_RECONNECT_DELAY = 20.0
RECONNECT_BACKOFF_BASE = 20.0
RECONNECT_BACKOFF_MAX = 120.0
NO_RESPONSE_LIMIT = 60

# ==================== GAMEPLAY (owned by br_engine.py) ====================
# No packet constants here on purpose. br_engine.py owns the wire format
# (cmd 20000 time-sync, cmd 20001 player-state sync, movement, match-end).
# Tune it from here by setting attributes on that module, e.g.:
#   br_engine.MOVEMENT_PATTERN = "circle"          # circle | random
#   br_engine.MOVEMENT_RADIUS = 180
#   br_engine.MOVEMENT_TICK_MS = 240
#   br_engine.ENABLE_LEGACY_ANTI_AFK_FIRE = True   # extra cmd-104 fire (off by default)
#   br_engine.MAX_MATCH_DURATION = 2400

# ==================== CREATE SLOW ====================
CREATE_MIN_WORKERS = 1
CREATE_BATCH_DELAY = 12.0
CREATE_BETWEEN_ACCOUNTS = 6.0

def _xga_sv() -> str:
    return str(int(time.time()))

def _panel_store():
    db = _panel.db
    return db if db is not None and db.bot_store_ready else None

# ==================== DEVICE ====================
def get_device_for_account(account_identifier: str) -> dict:
    acc_key = str(account_identifier)
    store = _panel_store()
    devices = store.bot_devices if store is not None else {}
    if store is None and os.path.exists(DEVICES_FILE):
        try:
            with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                devices = json.load(f)
        except Exception:
            pass
    if acc_key in devices:
        return devices[acc_key]
    new_device = {
        "unique_device_id": f"Google|{uuid.uuid4()}",
        "brand": "samsung",
        "model": "samsung SM-E135F",
        "gpu_renderer": "Mali-G52",
        "system_software": "Android OS 14 / API-34 (UP1A.231005.007/E135FXXSEEZE2)",
        "screen_width": 720,
        "screen_height": 1672,
        "screen_dpi": "338",
        "memory": 3702,
        "processor_details": "ARMv7 VFPv3 NEON | 2002 | 8",
        "client_ip": random.choice(REGIONAL_IPS.get("BD", ["103.145.210.140", "103.191.178.178"]))
    }
    if store is not None:
        store.save_bot_device(acc_key, new_device)
        return new_device
    devices[acc_key] = new_device
    try:
        with open(DEVICES_FILE, "w", encoding="utf-8") as f:
            json.dump(devices, f, indent=4)
    except Exception as e:
        print_error(f"Failed to save device mapping: {e}")
    return new_device

# ==================== DNS ====================
CLOUDFLARE_PRIMARY_DNS = "1.1.1.1"
CLOUDFLARE_SECONDARY_DNS = "1.0.0.1"
_DNS_CACHE: Dict[str, Tuple[str, float]] = {}
_DNS_CACHE_TTL = 300.0

async def resolve_host_cloudflare(hostname: str) -> str:
    if not hostname:
        return hostname
    parts = hostname.split('.')
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return hostname
    now = time.time()
    if hostname in _DNS_CACHE:
        ip, exp = _DNS_CACHE[hostname]
        if now < exp:
            return ip

    def _query_cloudflare(server_ip: str) -> Optional[str]:
        s = None
        try:
            tx_id = random.randint(1000, 65535)
            header = struct.pack(">HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
            qname = b"".join(bytes([len(part)]) + part.encode('ascii') for part in hostname.split('.')) + b"\x00"
            query_pkt = header + qname + struct.pack(">HH", 1, 1)
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1.2)
            s.sendto(query_pkt, (server_ip, 53))
            resp, _ = s.recvfrom(1024)
            if len(resp) >= 12:
                ancount = struct.unpack(">H", resp[6:8])[0]
                if ancount > 0:
                    offset = 12 + len(qname) + 4
                    for _ in range(ancount):
                        if offset >= len(resp): break
                        if (resp[offset] & 0xC0) == 0xC0:
                            offset += 2
                        else:
                            while offset < len(resp) and resp[offset] != 0:
                                offset += 1 + resp[offset]
                            offset += 1
                        if offset + 10 > len(resp): break
                        rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", resp[offset:offset+10])
                        offset += 10
                        if rtype == 1 and rdlen == 4 and offset + 4 <= len(resp):
                            return socket.inet_ntoa(resp[offset:offset+4])
                        offset += rdlen
        except Exception: pass
        finally:
            if s:
                try: s.close()
                except Exception: pass
        return None

    loop = asyncio.get_running_loop()
    ip = await loop.run_in_executor(None, _query_cloudflare, CLOUDFLARE_PRIMARY_DNS)
    if not ip:
        ip = await loop.run_in_executor(None, _query_cloudflare, CLOUDFLARE_SECONDARY_DNS)
    if not ip:
        try:
            ip_info = await loop.getaddrinfo(hostname, None, family=socket.AF_INET)
            if ip_info: ip = ip_info[0][4][0]
        except OSError:
            ip = None
    if ip and ip != hostname:
        _DNS_CACHE[hostname] = (ip, now + _DNS_CACHE_TTL)
    return ip or hostname

def optimize_tcp_socket(sock: socket.socket):
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
    except Exception: pass

def optimize_udp_socket(sock: socket.socket):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 131072)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 131072)
    except Exception: pass

# ==================== HTTP ====================
client = httpx.AsyncClient(
    verify=False, timeout=20.0, trust_env=False,
    limits=httpx.Limits(max_connections=100, max_keepalive_connections=50)
)

AES_KEY = b'Yg&tc%DEuh6%Zc^8'
AES_IV = b'6oyZDr22E3ychjM%'

CRC7_TABLE = bytes([
    0, 9, 18, 27, 36, 45, 54, 63, 72, 65, 90, 83, 108, 101, 126, 119,
    25, 16, 11, 2, 61, 52, 47, 38, 81, 88, 67, 74, 117, 124, 103, 110,
    50, 59, 32, 41, 22, 31, 4, 13, 122, 115, 104, 97, 94, 87, 76, 69,
    43, 34, 57, 48, 15, 6, 29, 20, 99, 106, 113, 120, 71, 78, 85, 92,
    100, 109, 118, 127, 64, 73, 82, 91, 44, 37, 62, 55, 8, 1, 26, 19,
    125, 116, 111, 102, 89, 80, 75, 66, 53, 60, 39, 46, 17, 24, 3, 10,
    86, 95, 68, 77, 114, 123, 96, 105, 30, 23, 12, 5, 58, 51, 40, 33,
    79, 70, 93, 84, 107, 98, 121, 112, 7, 14, 21, 28, 35, 42, 49, 56,
    65, 72, 83, 90, 101, 108, 119, 126, 9, 0, 27, 18, 45, 36, 63, 54,
    88, 81, 74, 67, 124, 117, 110, 103, 16, 25, 2, 11, 52, 61, 38, 47,
    115, 122, 97, 104, 87, 94, 69, 76, 59, 50, 41, 32, 31, 22, 13, 4,
    106, 99, 120, 113, 78, 71, 92, 85, 34, 43, 48, 57, 6, 15, 20, 29,
    37, 44, 55, 62, 1, 8, 19, 26, 109, 100, 127, 118, 73, 64, 91, 82,
    60, 53, 46, 39, 24, 17, 10, 3, 116, 125, 102, 111, 80, 89, 66, 75,
    23, 30, 5, 12, 51, 58, 33, 40, 95, 86, 77, 68, 123, 114, 105, 96,
    14, 7, 28, 21, 42, 35, 56, 49, 70, 79, 84, 93, 98, 107, 112, 121,
])

_DELTA = 0x9E3779B9
_ROUNDS = 16
_TEA_SUMS = tuple((_DELTA * i) & 0xFFFFFFFF for i in range(1, _ROUNDS + 1))
_TEA_SUMS_REV = _TEA_SUMS[::-1]
_FIELD_SIZES = {0: 1, 1: 2, 2: 2, 3: 1, 4: 2}
_FIELD_NAMES = {0: "sendOption", 1: "cmd", 2: "orderId", 3: "flags", 4: "length"}

# ==================== LOGGING ====================
class Colors:
    HEADER = '\033[95m'; GREEN = '\033[92m'; FAIL = '\033[91m'
    WARNING = '\033[93m'; CYAN = '\033[96m'; MAGENTA = '\033[95m'
    WHITE = '\033[97m'; ENDC = '\033[0m'

def print_colored(text, color=Colors.WHITE):
    try:
        print(f"{color}{text}{Colors.ENDC}")
    except Exception:
        try:
            print(f"{color}{text.encode('ascii', errors='replace').decode('ascii')}{Colors.ENDC}")
        except Exception: pass

def print_success(text):
    print_colored(f"[+] {text}", Colors.GREEN)
    try: bot_state.log(text, "success")
    except Exception: pass

def print_error(text):
    print_colored(f"[-] {text}", Colors.FAIL)
    try: bot_state.log(text, "error")
    except Exception: pass

def print_warning(text):
    print_colored(f"[!] {text}", Colors.WARNING)
    try: bot_state.log(text, "warning")
    except Exception: pass

def print_info(text):
    print_colored(f"[i] {text}", Colors.CYAN)
    try: bot_state.log(text, "info")
    except Exception: pass

# ==================== MATCH COUNTERS ====================
_match_counters: Dict[str, int] = {}
_match_counter_lock = asyncio.Lock()

async def _inc_match(uid: str) -> int:
    async with _match_counter_lock:
        _match_counters[uid] = _match_counters.get(uid, 0) + 1
        return _match_counters[uid]

async def _dec_match(uid: str) -> int:
    async with _match_counter_lock:
        if uid in _match_counters and _match_counters[uid] > 0:
            _match_counters[uid] -= 1
        return _match_counters.get(uid, 0)

async def _get_match_count(uid: str) -> int:
    async with _match_counter_lock:
        return _match_counters.get(uid, 0)

async def _get_total_match_count() -> int:
    async with _match_counter_lock:
        return sum(_match_counters.values())

# ==================== GLORY ====================
_glory_memo: Optional[int] = None

def _load_glory() -> int:
    global _glory_memo
    if _glory_memo is not None: return _glory_memo
    if os.path.exists(GLORY_FILE):
        try:
            with open(GLORY_FILE, "r", encoding="utf-8") as f:
                _glory_memo = int(json.load(f).get("glory", 0)); return _glory_memo
        except Exception: pass
    return 0

def _save_glory(n: int):
    global _glory_memo
    _glory_memo = int(n)
    try:
        with open(GLORY_FILE, "w", encoding="utf-8") as f:
            json.dump({"glory": n, "updated_at": datetime.now().isoformat()}, f, separators=(",", ":"))
    except Exception: pass

async def add_glory(n: int = 1) -> int:
    cur = _load_glory(); new_val = cur + n; _save_glory(new_val)
    print_success(f"[GLORY] {cur} -> {new_val} (+{n})")
    return new_val

# ==================== ACCOUNTS FILE ====================
_ACC_FILE_LOCK = asyncio.Lock()

def _json_serializer(obj):
    if isinstance(obj, (bytes, bytearray)):
        return {"__bytes_hex__": bytes(obj).hex()}
    raise TypeError(f"Type {type(obj)} not serializable")

def _json_deserializer(obj):
    if isinstance(obj, dict):
        if "__bytes_hex__" in obj and len(obj) == 1:
            try: return bytes.fromhex(obj["__bytes_hex__"])
            except Exception: return b""
        return {k: _json_deserializer(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_deserializer(x) for x in obj]
    return obj

def _load_accounts_file() -> list:
    if not os.path.exists(ACCOUNTS_FILE): return []
    try:
        with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f); return d if isinstance(d, list) else []
    except Exception: return []

async def _save_account_entry(entry: dict):
    async with _ACC_FILE_LOCK:
        accs = _load_accounts_file()
        uid = str(entry.get("uid", ""))
        for i, a in enumerate(accs):
            if str(a.get("uid")) == uid:
                accs[i] = {**a, **entry}; break
        else:
            accs.append(entry)
        tmp = ACCOUNTS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(accs, f, indent=2, ensure_ascii=False, default=_json_serializer)
        os.replace(tmp, ACCOUNTS_FILE)

# ==================== TOKEN CACHE ====================
_token_cache_memo: Dict[str, Any] = {}
_token_cache_memo_time: float = 0.0
_TOKEN_CACHE_MEMO_TTL = 5.0

def _load_token_cache() -> Dict[str, Any]:
    global _token_cache_memo, _token_cache_memo_time
    store = _panel_store()
    if store is not None: return store.bot_tokens
    now = time.time()
    if _token_cache_memo and (now - _token_cache_memo_time) < _TOKEN_CACHE_MEMO_TTL:
        return _token_cache_memo
    if not os.path.exists(TOKEN_CACHE_FILE): return {}
    try:
        with open(TOKEN_CACHE_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content: return {}
        data = json.loads(content)
        if not isinstance(data, dict): raise ValueError("Cache root must be dict")
        parsed = _json_deserializer(data)
        _token_cache_memo = parsed; _token_cache_memo_time = now
        return parsed
    except Exception as e:
        print_error(f"Token cache corrupt → deleting: {e}")
        try: os.remove(TOKEN_CACHE_FILE)
        except Exception: pass
        return {}

def _save_token_cache(cache: Dict[str, Any]):
    global _token_cache_memo, _token_cache_memo_time
    try:
        tmp_file = TOKEN_CACHE_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, default=_json_serializer)
        os.replace(tmp_file, TOKEN_CACHE_FILE)
        _token_cache_memo = cache; _token_cache_memo_time = time.time()
    except Exception as e:
        print_error(f"Token cache save error: {e}")

def cache_get(uid: str) -> Optional[Dict]:
    cache = _load_token_cache()
    entry = cache.get(str(uid))
    if not entry: return None
    if time.time() - entry.get("cached_at", 0) > TOKEN_CACHE_TTL:
        print_info(f"[CACHE] UID {uid} expired."); cache_invalidate(uid); return None
    if str(entry.get("account_id", "")).isdigit():
        entry["account_id"] = int(entry["account_id"])
    if isinstance(entry.get("aes_ak"), str) and entry["aes_ak"]:
        try: entry["aes_ak"] = bytes.fromhex(entry["aes_ak"])
        except Exception: entry["aes_ak"] = AES_KEY
    if isinstance(entry.get("iv_i"), str) and entry["iv_i"]:
        try: entry["iv_i"] = bytes.fromhex(entry["iv_i"])
        except Exception: entry["iv_i"] = AES_IV
    return entry

def cache_set(uid: str, account_data: Dict):
    entry = dict(account_data)
    if isinstance(entry.get("aes_ak"), (bytes, bytearray)):
        entry["aes_ak"] = bytes(entry["aes_ak"]).hex()
    if isinstance(entry.get("iv_i"), (bytes, bytearray)):
        entry["iv_i"] = bytes(entry["iv_i"]).hex()
    entry["cached_at"] = time.time()
    store = _panel_store()
    if store is not None:
        store.save_bot_token(str(uid), entry)
    else:
        cache = _load_token_cache()
        cache[str(uid)] = entry
        _save_token_cache(cache)
    print_success(f"[CACHE] Saved credentials for UID {uid}")

def cache_invalidate(uid: str):
    store = _panel_store()
    if store is not None:
        if str(uid) in store.bot_tokens:
            store.delete_bot_token(str(uid)); print_warning(f"[CACHE] Invalidated: {uid}")
        return
    cache = _load_token_cache()
    if str(uid) in cache:
        del cache[str(uid)]; _save_token_cache(cache)
        print_warning(f"[CACHE] Invalidated: {uid}")

# ==================== CRYPTO ====================
def aes_cbc_encrypt_sync(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plaintext, AES.block_size))

async def aes_encrypt(payload, key, iv):
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(payload, AES.block_size))

def decode_varint(data: bytes, offset: int) -> Tuple[Optional[int], int]:
    result = 0; shift = 0
    while offset < len(data):
        b = data[offset]; offset += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80): return result, offset
        shift += 7
        if shift > 64: return None, offset
    return None, offset

def encode_varint(n: int) -> bytes:
    res = []
    while True:
        b = n & 0x7F; n >>= 7
        if n: res.append(b | 0x80)
        else: res.append(b); break
    return bytes(res)

# ==================== TCP STARTUP ====================
async def build_tcp_startup_packet(account_id, token, server_time, key, iv, region="BD", typ='OnLine'):
    uid_hex = f"{int(account_id):016x}"
    timestamp_hex = f"{int(server_time):08x}"
    encode_token = token.encode()
    encrypted_packet = (await aes_encrypt(encode_token, key, iv)).hex()
    encrypted_packet_length = f"{len(encrypted_packet) // 2:08x}"
    reg = str(region).upper() if region else "BD"
    if typ == 'OnLine':
        prefix = '7319' if reg in ('BD', 'ID') else ('7314' if reg == 'IND' else '7315')
        return f"{prefix}{uid_hex}{timestamp_hex}00000000{timestamp_hex}{encrypted_packet_length}{encrypted_packet}"
    else:
        prefix = '9219' if reg in ('BD', 'ID') else ('9214' if reg == 'IND' else '9215')
        return f"{prefix}{uid_hex}{timestamp_hex}{encrypted_packet_length}{encrypted_packet}"

async def send_keep_alive(region="BD"):
    try:
        reg = str(region).upper() if region else "BD"
        ka_hex = "0219" if reg in ("BD", "ID") else ("0214" if reg == "IND" else "0215")
        return bytes.fromhex(ka_hex)
    except Exception:
        return bytes.fromhex("0219")

# ==================== BR_HEX START MATCH ====================
BR_HEX = (
    "12ff093a111a064555524f50450a044944433110aa013a101a064555524f50450a044944433210316290094207312e3133352e32"
    "0a80013038384638324246303241393637363730323031303130303030303030303030303030313630303031303031353030303232"
    "3246393745454530463030303030303436373632353134303030303030303030303030303030303030303030303030303030303030"
    "3030303030303066663030303030303030636163666131366410241afb02735d5e571400024a775d45414d1a041b1c001f110104"
    "49715f4243481a001e1d071c1703004b1a4066785c524570735c51486775421b5c5a4c07504042685a63610816054e19025e7519"
    "6001477c015165406370195f5547404e4550640103020f1304064863754268676c755f65576e40467e5f0a417a4701026d675d6e"
    "73670b1108495a4c6a0b78470b740065645e525a057258425f584a447d4e6759440c11044e7c596d7f4b625f7d04055a47505c4e"
    "1d6b5b4107447d7201057d7f0f14084e430457674f7e517d72015172415d027473577c4d615f79535256780911030f4d5e027a79"
    "7f614165067806505d53777750475e75064257076500460817014e741e7e5078487e7a7c465e7669767153497064605a737667"
    "7773550d160148037e18675966787f4c42607a645f577e7b441b460776026b18685d0b110205490060020f7067617565467470"
    "6671797f41067346677c4e06585e780f15074c57047b40517075415f6364027259674b5b0166407f7340600407770a22047a5d"
    "5c52300b3a0a16730506716272751613480350015ae90403626253513635686e556f4e36416456324b796f566c636f47777648"
    "4f624e56526c4d727073504b4f43654177616848494176795556497273743752737149734a7a786b3247525268377a2f637664"
    "626d504f6a73552f79626d38547a4c69586d2f474351696d494b53486833447955726f39515152756c34545350626d6d624b79"
    "49565937545671577059455372323646572f59624578507338514f706d317372785455736c30796a434144444d4f34616a654b"
    "615753366361496c554b4963797a494e396d52516f715277687939797257476d337a644345337a6a61436f492f5a585233656f"
    "65365a42647a64677654636b6b665733356e4d4c6a6a565072564b6433523172756174394e50514150724a5546627859696c4c"
    "5a3859707336654d5447666b6649793574666a526c314d4648706b51774c6373374439656378566c41636f374e664f6d2b3065"
    "4756466c4434744478706771385533595973587645384842502f70666c767a737138316a32524f4d7857437556445442492f68"
    "4735625462773166456e4249725162762b636144775147696f74554e316d4c4b77734379456f4766706746614251457645672b"
    "736a764c4c78704743334c304a5344532f74526169504354553344374e6249306547516651622f5a466f4c36455630775a324d"
    "6f583932414c572f5049752f56634663584e70596b356f7966326151416a536971486a2f363276354843644f52555130357875"
    "4e6171795251625653704654303137655237675255636b4966366c6f447476342b514e4a4670766d74757077707774396a5a59"
    "74437a4b56743657726d6e36785837706658456251555434684f37580a0101100140014a0801090a0b121920275801"
    "a201050803108b03a201050804108803a20105080510c001a20105081d10cc01a2010408161078a20105080e10af01a2010208150801"
)

async def start_game_lone_wolf(region, client_version, writer, key, iv):
    packet = bytes.fromhex(BR_HEX)
    try:
        proto = thunderFF_pb2.StartMatch()
        proto.ParseFromString(packet)
        if hasattr(proto, "main") and hasattr(proto.main, "region_list") and len(proto.main.region_list) > 0:
            proto.main.region_list[0].region = region
            if len(proto.main.region_list) > 1:
                proto.main.region_list[1].region = region
        if hasattr(proto, "main") and hasattr(proto.main, "client_version"):
            proto.main.client_version.remote_version = client_version or CLIENT_VERSION
        packet = proto.SerializeToString()
    except Exception:
        pass

    encrypted_packet = (await aes_encrypt(packet, key, iv)).hex()
    packet_length = len(encrypted_packet) // 2
    hex_length = hex(packet_length)[2:]
    hex_length = hex_length if len(hex_length) > 1 else "0" + hex_length
    reg = str(region or "BD").upper()
    pfx = "0319" if reg in ("BD", "ID") else ("0314" if reg == "IND" else "0315")
    final_packet = pfx + "0" * (8 - len(hex_length)) + hex_length + encrypted_packet
    writer.write(bytes.fromhex(final_packet))
    await writer.drain()
    print_success(f"[LONE WOLF] BR StartMatch sent ({packet_length}B, {pfx})")

# ==================== HELLO / UDP BUILDERS ====================
async def has_ssan_zig(n):
    z = (n << 1) & 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while z >= 0x80:
        out.append((z & 0x7F) | 0x80); z >>= 7
    out.append(z)
    return bytes(out)

async def uleb_encode(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n: b |= 0x80
        out.append(b)
        if not n: break
    return bytes(out)

def _tea_cbc_encrypt_sync(padded, key_bytes):
    k0, k1, k2, k3 = struct.unpack_from("<4I", key_bytes)
    n = len(padded) // 8
    words = struct.unpack(f"<{2 * n}I", padded[:n * 8])
    out = [0] * (2 * n)
    M, sums = 0xFFFFFFFF, _TEA_SUMS
    pc0 = pc1 = pi0 = pi1 = 0
    for b in range(n):
        x0 = words[2 * b] ^ pc0; x1 = words[2 * b + 1] ^ pc1
        v0, v1 = x0, x1
        for s in sums:
            v0 = (v0 + ((((v1 << 4) + k0) ^ (v1 + s) ^ ((v1 >> 5) + k1)) & M)) & M
            v1 = (v1 + ((((v0 << 4) + k2) ^ (v0 + s) ^ ((v0 >> 5) + k3)) & M)) & M
        pc0 = out[2 * b] = v0 ^ pi0
        pc1 = out[2 * b + 1] = v1 ^ pi1
        pi0, pi1 = x0, x1
    return struct.pack(f"<{2 * n}I", *out) + bytes(padded[n * 8:])

async def tea_cbc_encrypt(padded, key_bytes):
    return _tea_cbc_encrypt_sync(padded, key_bytes)

async def build_padded(content):
    pad_len = (8 - (len(content) + 10) % 8) % 8
    return bytes([pad_len, 0, 0]) + b"\x00" * pad_len + content + b"\x00" * 7

async def encode_header(layout, send_option, cmd, order_id, flags, length, k, v80):
    out = bytearray()
    for code in layout:
        value = {0: send_option, 1: cmd, 2: order_id, 3: flags, 4: length}[code]
        if _FIELD_SIZES[code] == 1:
            out.append((value & 0xFF) ^ k)
        else:
            v = ((value & 0xFFFF) ^ v80) & 0xFFFF
            out.append(v & 0xFF); out.append((v >> 8) & 0xFF)
    return bytes(out)

def _crc7_sync(crc, buf):
    c, table = crc & 0x7F, CRC7_TABLE
    for b in buf:
        c = table[((c << 1) ^ b) & 0xFF] & 0x7F
    return c

async def crc7_buff(crc, buf):
    return _crc7_sync(crc, buf)

async def sv_frame(msg_key, layout, send_option, cmd, order_id, flags, content, key, encrypted=True):
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    body = await tea_cbc_encrypt(await build_padded(content), key) if encrypted else content
    hdr = bytearray([msg_key, 0]) + await encode_header(layout, send_option, cmd, order_id, flags, len(body), k, v80)
    packet = bytearray(hdr + body)
    packet[1] = await crc7_buff(0, bytes(packet[2:])) & 0x7F
    return bytes(packet)

async def build_match_startup_packets(token, udp_key, match_code, account_id, block_val,
                                      server_ip="", region="BD", client_version=CLIENT_VERSION,
                                      client_version_code=CLIENT_VERSION_CODE, access_token=""):
    token = token.strip()
    udp_key = bytes.fromhex(udp_key)
    match_code = [int(ch) for ch in str(match_code).strip()]
    thunder_jwt = token[:660] if len(token) > 660 else token
    sharma_jwt = token[660:] if len(token) > 660 else ""
    encoded_thunder_jwt = thunder_jwt.encode() if isinstance(thunder_jwt, str) else thunder_jwt
    encoded_sharma_jwt = sharma_jwt.encode() if isinstance(sharma_jwt, str) else sharma_jwt
    garena420 = await has_ssan_zig(len(encoded_thunder_jwt)) + encoded_thunder_jwt
    reg = str(region).upper() if region else "BD"
    csoversea_block = bytes.fromhex(
        "ca0163736f7665727365612e636173746c652e66726565666972656d6f62696c652e636f6d"
        "3b302e302e302e303b35302e3130392e32372e3133343b3132392e3232362e322e313633"
        "3b3132392e3232362e312e31333b3132392e3232362e312e313600000000000001000000"
        "0000000000000000000100000800000100000000000100a8a2d7bebd8d8bdf110200"
    )
    mid = bytes.fromhex('0000000001000102030101') + await has_ssan_zig(len(reg)) + reg.encode()
    mid += bytes.fromhex('0001030003000004')
    mid += await has_ssan_zig(len(client_version)) + client_version.encode()
    mid += await has_ssan_zig(len(client_version_code)) + client_version_code.encode()
    mid += csoversea_block
    clean_ip = server_ip.split(':')[0] if server_ip else "0.0.0.0"
    mid += await has_ssan_zig(len(clean_ip)) + clean_ip.encode()
    clean_acc_tok = access_token.strip() if access_token else ""
    if clean_acc_tok:
        mid += await has_ssan_zig(len(clean_acc_tok)) + clean_acc_tok.encode()
    mid += await has_ssan_zig(len(encoded_sharma_jwt)) + encoded_sharma_jwt
    tg_garena420 = (
        await uleb_encode(int(account_id)) + await uleb_encode(int(block_val)) +
        await uleb_encode(1) + await uleb_encode(43) + await uleb_encode(int(block_val)) +
        await uleb_encode(11) + mid
    )
    process = await sv_frame(0x5E, match_code, 2, 447, 0, 1, garena420, udp_key)
    loading = await sv_frame(0x5A, match_code, 2, 448, 1, 1, tg_garena420, udp_key)
    return process.hex(), loading.hex()

async def produce_xor_key(secret_key):
    k = secret_key[0] if secret_key and len(secret_key) > 0 else 10
    return k, ((k << 8) | k) & 0xFFFF

async def parse_layout(layout):
    if isinstance(layout, str):
        return [int(ch) for ch in layout.strip()]
    return list(layout)

def _tea_cbc_decrypt_sync(body, key_bytes):
    k0, k1, k2, k3 = struct.unpack_from("<4I", key_bytes)
    n = len(body) // 8
    words = struct.unpack(f"<{2 * n}I", body[:n * 8])
    out = [0] * (2 * n)
    M, sums = 0xFFFFFFFF, _TEA_SUMS_REV
    pi0 = pi1 = pc0 = pc1 = 0
    for b in range(n):
        c0, c1 = words[2 * b], words[2 * b + 1]
        v0, v1 = c0 ^ pi0, c1 ^ pi1
        for s in sums:
            v1 = (v1 - ((((v0 << 4) + k2) ^ (v0 + s) ^ ((v0 >> 5) + k3)) & M)) & M
            v0 = (v0 - ((((v1 << 4) + k0) ^ (v1 + s) ^ ((v1 >> 5) + k1)) & M)) & M
        out[2 * b] = v0 ^ pc0; out[2 * b + 1] = v1 ^ pc1
        pi0, pi1, pc0, pc1 = v0, v1, c0, c1
    return struct.pack(f"<{2 * n}I", *out) + bytes(n * 8 < len(body) and len(body) - n * 8 or 0)

async def tea_cbc_decrypt(body, key_bytes):
    return _tea_cbc_decrypt_sync(body, key_bytes)

async def build_hello_packet(text, key, layout):
    data = text.encode("utf-8")
    if len(data) > 25:
        raise ValueError(f"Text is too long ({len(data)} bytes)")
    content = b"\x10\x00\x00\x00" + data + b"\x00" * (29 - 4 - len(data))
    k, v80 = await produce_xor_key(key)
    layout = await parse_layout(layout)
    padded = await build_padded(content)
    enc_body = await tea_cbc_encrypt(padded, key)
    header_bytes = await encode_header(layout, 1, 1, 0, 1, len(enc_body), k, v80)
    packet = bytearray([0x63, 0x00]) + header_bytes + enc_body
    packet[1] = await crc7_buff(0, packet[2:]) & 0x7F
    return bytes(packet).hex()

async def classify(frame):
    cmd = frame["cmd"]
    msg_name = MESSAGE_ID_TO_NAME.get(cmd, f"UNKNOWN_{cmd}")
    if msg_name == "UDP_HELLO": return "HELLO"
    if msg_name == "UDP_ACK": return "ACK"
    if msg_name == "UDP_PING": return "PING"
    if msg_name == "RUDP_JOIN_MATCH": return "JOIN_MATCH"
    if msg_name.startswith("RUDP_"): return msg_name
    if msg_name.startswith("UDP_"): return msg_name
    return "DATA"

async def build_packet(msg_key, layout, send_option, cmd, order_id, flags, content, key, encrypted=True):
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    body = await tea_cbc_encrypt(await build_padded(content), key) if encrypted else content
    hdr = bytearray([msg_key, 0])
    for code in layout:
        value = {0: send_option, 1: cmd, 2: order_id, 3: flags, 4: len(body)}[code]
        if _FIELD_SIZES[code] == 1:
            hdr.append((value & 0xFF) ^ k)
        else:
            v = ((value & 0xFFFF) ^ v80) & 0xFFFF
            hdr.append(v & 0xFF); hdr.append((v >> 8) & 0xFF)
    packet = bytearray(hdr + body)
    packet[1] = await crc7_buff(0, bytes(packet[2:])) & 0x7F
    return bytes(packet)

async def layouts_from_mask(mask):
    ru = [int(c) for c in str(mask).strip()]
    nr = [c for c in ru if c != 2]
    return ru, nr

async def reply_for(frame, key, mask, ack_key=0x68, ping_key=0x6D, hello_key=0x5B, ack_style="short"):
    ru, nr = await layouts_from_mask(mask)
    typ = await classify(frame)
    if typ == "HELLO":
        if ack_style == "echo":
            content = frame["content"] if frame["content"] else b"\x10\x00\x00\x00"
            return typ, await build_packet(hello_key, nr, 1, 1, None, 1, content, key)
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, b"\x01\x00", key)
    if typ == "ACK":
        content = frame["content"] if frame["content"] else b"\x01\x00"
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, content, key)
    if typ == "PING":
        c = frame["content"]
        counter = c[:4] if len(c) >= 4 else c
        return typ, await build_packet(ping_key, nr, 0, 3, None, 0, counter + b"\x00\x00\x00", key, encrypted=False)
    if typ == "JOIN_MATCH":
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, b"\x02\x00", key)
    return typ, None

async def keepalive_ping(sock, ip, port, key_bytes, mask, stop_event):
    nr = (await layouts_from_mask(mask))[1]
    ping_keys = [0x66, 0x6D, 0x69, 0x6C, 0x6B, 0x6E, 0x6F, 0x70]
    loop = asyncio.get_event_loop()
    i = 0
    while not stop_event.is_set():
        pk = ping_keys[i % len(ping_keys)]
        counter = int(time.time() * 1000) & 0xFFFFFFFF
        pkt = await build_packet(pk, nr, 0, 3, None, 0, struct.pack("<I", counter) + b"\x00\x00\x00", key_bytes, encrypted=False)
        try: await loop.sock_sendto(sock, pkt, (ip, port))
        except Exception: pass
        i += 1
        try: await asyncio.wait_for(stop_event.wait(), timeout=3.0)
        except asyncio.TimeoutError: pass

async def parse_results(parsed):
    out = {}
    for r in parsed:
        fd = {'wire_type': r.wire_type}
        if r.wire_type in ('varint', 'string', 'bytes'):
            fd['data'] = r.data
        elif r.wire_type == 'length_delimited':
            fd['data'] = await parse_results(r.data.results)
        out[r.field] = fd
    return out

async def decode_protobuf(data):
    parsed = Parser().parse(data)
    return json.dumps(await parse_results(parsed))

async def try_header(buf, layout, k, v80):
    off = 2; out = {}
    for code in layout:
        size = _FIELD_SIZES[code]
        if off + size > len(buf): return None
        out[_FIELD_NAMES[code]] = (buf[off] ^ k) if size == 1 else ((buf[off] | (buf[off + 1] << 8)) ^ v80) & 0xFFFF
        off += size
    out["headerLen"] = off
    return out

async def oicq_unpad(padded):
    if not padded or len(padded) < 8: return None
    if not all(padded[-1 - i] == 0 for i in range(7)): return None
    pad_len = padded[0] & 0x07
    s = 3 + pad_len; e = len(padded) - 7
    return padded[s:e] if s < e else b""

async def decode_packet(packet, key, mask=None):
    data = bytes(packet) if isinstance(packet, bytes) else bytes.fromhex(packet)
    if len(data) < 8: return None
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    crc_ok = (data[1] & 0x7F) == await crc7_buff(0, data[2:])
    candidates = []
    if mask:
        ru, nr = await layouts_from_mask(mask)
        layouts = [("RUDP", ru), ("nonRUDP", nr)]
    else:
        layouts = [("RUDP", list(p)) for p in itertools.permutations([0, 1, 2, 3, 4])]
        layouts += [("nonRUDP", list(p)) for p in itertools.permutations([0, 1, 3, 4])]
    for kind, layout in layouts:
        f = await try_header(data, layout, k, v80)
        if not f: continue
        if f["flags"] > 7 or f["sendOption"] > 7: continue
        if f["length"] != len(data) - f["headerLen"]: continue
        body = data[f["headerLen"]:f["headerLen"] + f["length"]]
        content = None; padded = None
        if f["flags"] & 1:
            if len(body) < 8 or len(body) % 8 != 0: continue
            padded = await tea_cbc_decrypt(body, key)
            content = await oicq_unpad(padded)
            if content is None: continue
        else:
            content = body
        score = (1 if crc_ok else 0) + (1 if content is not None else 0)
        candidates.append({
            "kind": kind, "layout": layout, "headerLen": f["headerLen"],
            "msgKey": data[0], "cmd": f["cmd"], "flags": f["flags"],
            "sendOption": f["sendOption"], "orderId": f.get("orderId"),
            "length": f["length"], "content": content, "crcOk": crc_ok,
            "padded": padded, "score": score, "total": len(data),
        })
    if not candidates: return None
    candidates.sort(key=lambda c: (c["kind"] == "RUDP" or c["kind"] == "nonRUDP", c["score"]), reverse=True)
    return candidates[0]

# ==================== PLAY GAME ====================
# Gameplay is OWNED by br_engine.py. The old code in this spot built a guessed
# "simple protobuf" 2001 packet plus an invented MATCH_LOADING_END (cmd 899) --
# Garena ignores both, so the match joined and then sat there: exp 0, no glory.
# br_engine.play_game() does the whole real sequence:
#   HELLO -> ACK -> startup frames (cmd 447 process / 448 loading, already built
#   by build_match_startup_packets above) -> phase_tick_2000_worker (cmd 20000
#   server-time sync) + auto_move_loop (cmd 20001 position/stick/vel/facing sync,
#   which is what actually keeps the bot alive = anti-AFK) -> match-end cmds
#   (4/5/103/407/3500) -> glory + on_match_complete.
# Signature kept identical so existing call sites keep working.

async def play_game(server_ip_port, thunder, sharma, udp_key, match_code,
                    account_id, player_region, client_version, key, iv,
                    match_index: int, bot_uid: Optional[str] = None):
    global _glory_memo
    stat_uid = str(bot_uid or account_id)
    try:
        return await br_engine.play_game(
            server_ip_port, thunder, sharma, udp_key, match_code,
            account_id, player_region, client_version, key, iv,
            match_index, bot_uid=bot_uid,
        )
    except Exception as e:
        print_error(f"[MATCH #{match_index}] engine error: {e}")
        return f"match #{match_index} error"
    finally:
        # br_engine writes glory.json itself -> drop our stale in-memory copy
        _glory_memo = None
        remaining = await _dec_match(stat_uid)
        total = await _get_total_match_count()
        print_info(f"[MATCH #{match_index}] Closed. UID active: {remaining} | Total active: {total}")
        try:
            bot_state.update_status(stat_uid, "IN_MATCH" if remaining > 0 else "ONLINE", remaining)
        except Exception:
            pass

# ==================== FUNCTIONAL LONE WOLF ====================
async def functional_lone_wolf(addrs, starter_packet, account_region, client_version,
                                key, iv, account_id="", account_data=None, max_reconnects=3):
    """Gateway + match loop -> br_engine.functional_battle_royale (the real engine).

    Why the old loop is gone: it built the UDP startup frames with a 660-byte JWT
    split and no OB56 JOIN_PREPARE_EXT (cmd 447 / order 1) frame, so the match
    server accepted the handshake and then never sent a single game-sync packet:

        [MATCH #1] UDP Handshake -> 38.54.70.222:10012
        [MATCH #1] Startup delivered
        [MATCH #1] Ended early without sync (No game sync 90s)   <-- 0 XP, no level up

    It also fired a brand-new StartMatch 15s after a match started, while match #1
    was still live, throwing away the slot you just got.

    br_engine owns the correct sequence now:
      token/cache -> gateway -> StartMatch -> real 447/448 startup frames
      -> cmd 20000 time sync + cmd 20001 position/move sync -> match end -> glory
      -> only then a new search.
    """
    try:
        return await br_engine.functional_battle_royale(
            addrs, starter_packet, account_region, client_version, key, iv,
            account_id=account_id,
            account_data=account_data,
            account_level=int((account_data or {}).get("level", 1) or 1),
            max_reconnects=max_reconnects,
        )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print_error(f"[FUNCTIONAL] engine error ({type(e).__name__}): {e}")
        return None

async def informational(addrs, starter_packet, key, iv, region="BD", max_reconnects=3):
    return  # DISABLED

# ==================== ACCOUNT PROCESSORS ====================
def _register_credentials(account_data: Dict):
    try:
        acc_id = str(account_data['account_id'])
        bot_state.account_credentials[acc_id] = account_data
        if account_data.get('auth_uid'):
            bot_state.account_credentials[str(account_data['auth_uid'])] = account_data
        if account_data.get('auth_token'):
            bot_state.account_credentials[f"tok_{account_data['auth_token'][:20]}"] = account_data
    except Exception: pass

async def process_account_uid_pass(uid: str, password: str, region_override: Optional[str] = None) -> Optional[Dict]:
    cached = cache_get(uid)
    if cached:
        print_success(f"[CACHE HIT] UID {uid}")
        acc_id = str(cached['account_id'])
        bot_state.register_account(
            uid=acc_id, nickname=cached.get('nickname', f"Player_{acc_id}"),
            region=cached.get('region', 'BD'), level=cached.get('level', 1),
            exp=cached.get('exp', 0), likes=cached.get('likes', 0)
        )
        _register_credentials(cached)
        return cached

    if not _HAS_GUEST_GEN:
        print_error("guest_generator.py missing — cannot login")
        return None

    print_info(f"[LOGIN] Full OB56 login for UID {uid}...")
    try:
        def _sync_login():
            api = GarenaClient()
            eff_region = canonical_region(region_override or "BD")
            release_v, game_version, login_url, gop_url, app_version = fetch_version_config(eff_region, api.session)
            lang = registration_lang(eff_region)
            tok = api.grant_token(int(uid), password, gop_url, app_version, region=eff_region)
            if not tok:
                print_warning(f"[LOGIN] grant_token failed: {api.last_error}")
                return None
            open_id = tok["open_id"]; access_token = tok["access_token"]; platform = tok.get("platform", 4)
            client_ip = random.choice(REGIONAL_IPS.get(eff_region, REGIONAL_IPS["BD"]))
            device_id = f"Google|{uuid.uuid4()}"
            major_payload, login_payload = build_login_and_data_payloads(
                access_token, open_id, platform, GGConfig.GAME_VERSION, lang, eff_region,
                client_ip, device_id=device_id, client_version_code=GGConfig.GAME_VERSION_CODE
            )
            res_json = api.major_login(major_payload, login_url, release_v)
            if not res_json:
                print_warning(f"[LOGIN] major_login failed: {api.last_error}"); return None

            def _gd(rj, k):
                v = rj.get(str(k))
                if isinstance(v, dict) and "data" in v: return v["data"]
                if k in rj and not isinstance(rj[k], dict): return rj[k]
                return None

            jwt_token = _gd(res_json, 8); server_url_raw = _gd(res_json, 10); account_id = _gd(res_json, 1)
            if not jwt_token:
                print_warning("[LOGIN] no jwt in response"); return None
            if eff_region == "IND" and ("ppmainecoonghj.com" in str(server_url_raw) or not server_url_raw):
                server_url_raw = "https://clientbp.freefireind.in"
            server_time = _gd(res_json, 21); aes_ak = _gd(res_json, 22); iv_i = _gd(res_json, 23)
            if "__RAW_HEX__" in res_json and "__OFFSET__" in res_json:
                try:
                    _raw = bytes.fromhex(res_json["__RAW_HEX__"])[int(res_json["__OFFSET__"]):]
                    _off = 0; _rf = {}
                    while _off < len(_raw):
                        _tag, _off = decode_varint(_raw, _off)
                        if _tag is None: break
                        _fn, _wt = _tag >> 3, _tag & 7
                        if _wt == 0: _, _off = decode_varint(_raw, _off)
                        elif _wt == 2:
                            _ln, _off = decode_varint(_raw, _off)
                            if _ln is None or _off + _ln > len(_raw): break
                            _rf[_fn] = _raw[_off:_off + _ln]; _off += _ln
                        elif _wt == 1: _off += 8
                        elif _wt == 5: _off += 4
                        else: break
                    if isinstance(_rf.get(22), (bytes, bytearray)) and len(_rf[22]) == 16: aes_ak = _rf[22]
                    if isinstance(_rf.get(23), (bytes, bytearray)) and len(_rf[23]) == 16: iv_i = _rf[23]
                except Exception: pass
            ld_data = api.get_login_data(login_payload, jwt_token, server_url_raw, release_v)
            level = 1; exp = 0; nickname = f"Player_{uid}"; func_addrs = ""; info_addrs = ""
            if ld_data:
                def _gf(f, d=None):
                    v = ld_data.get(str(f), {}).get("data")
                    return v if v is not None else d
                level = int(_gf(6, 1) or 1); exp = int(_gf(7, 0) or 0)
                nickname = _gf(4, nickname) or nickname
                func_addrs = _gf(14, "") or ""; info_addrs = _gf(32, "") or ""
                ld_acc = _gf(1)
                if ld_acc: account_id = ld_acc
            ak_hex = aes_ak.hex() if isinstance(aes_ak, (bytes, bytearray)) else str(aes_ak or "")
            iv_hex = iv_i.hex() if isinstance(iv_i, (bytes, bytearray)) else str(iv_i or "")
            ak_bytes = bytes.fromhex(ak_hex) if len(ak_hex) == 32 else AES_KEY
            iv_bytes = bytes.fromhex(iv_hex) if len(iv_hex) == 32 else AES_IV
            return {
                'account_id': int(account_id or uid), 'nickname': nickname, 'region': eff_region,
                'level': level, 'exp': exp, 'likes': 0,
                'open_id': open_id, 'access_token': access_token, 'platform': str(platform),
                'token': jwt_token,
                'server_time': int(server_time) if (server_time and str(server_time).isdigit()) else int(time.time()),
                'aes_ak': ak_bytes, 'iv_i': iv_bytes,
                'functional_addrs': func_addrs, 'informational_addrs': info_addrs,
                'release_version': release_v, 'client_version': game_version,
                'server_url': server_url_raw, 'login_payload_data': major_payload,
                'auth_type': 'guest', 'auth_uid': uid, 'auth_password': password,
            }

        loop = asyncio.get_event_loop()
        account_data = await loop.run_in_executor(None, _sync_login)
        if not account_data: return None
        acc_id = str(account_data['account_id'])
        bot_state.register_account(
            uid=acc_id, nickname=account_data['nickname'],
            region=account_data['region'], level=account_data['level'],
            exp=account_data['exp'], likes=0
        )
        _register_credentials(account_data)
        cache_set(uid, account_data)
        print_success(f"[LOGIN] OK — UID={acc_id} region={account_data['region']} func={account_data.get('functional_addrs', '')}")
        return account_data
    except Exception as e:
        print_error(f"process_account_uid_pass error: {type(e).__name__} -> {e}")
        return None

async def run_account_worker(account_data: Dict, label: str):
    acc_id = str(account_data['account_id'])
    informational_task = None; exp_task = None
    try:
        reg = account_data.get('region', 'BD')
        tcp_packet_online = await build_tcp_startup_packet(
            account_data['account_id'], account_data['token'], account_data['server_time'],
            account_data['aes_ak'], account_data['iv_i'], region=reg, typ='OnLine'
        )
        if account_data.get('functional_addrs'):
            functional_task = asyncio.create_task(functional_lone_wolf(
                account_data['functional_addrs'], tcp_packet_online,
                account_data['region'], account_data['client_version'],
                account_data['aes_ak'], account_data['iv_i'],
                account_id=acc_id, account_data=account_data
            ))
            await functional_task
        else:
            print_warning(f"[WORKER] No functional_addrs — profile mode for {acc_id}")
            while True: await asyncio.sleep(60)
    except asyncio.CancelledError: raise
    except Exception as e:
        print_error(f"run_account_worker error for {label}: {type(e).__name__} -> {e}")
    finally:
        for t in (informational_task, exp_task):
            if t and not t.done(): t.cancel()
        for t in (informational_task, exp_task):
            if t:
                try: await t
                except (asyncio.CancelledError, Exception): pass

async def account_loop_guest(uid: str, password: str, worker_key: Optional[str] = None, region_override: Optional[str] = None):
    while True:
        try:
            print_info(f"[LOGIN] Starting login for Guest UID: {uid}...")
            try: bot_state.update_status(str(uid), "CONNECTING")
            except Exception: pass
            account_data = await process_account_uid_pass(uid, password, region_override)
            if not account_data:
                print_error(f"Login failed for UID: {uid}. Cooling down 60s...")
                try: bot_state.update_status(str(uid), "ERROR")
                except Exception: pass
                await asyncio.sleep(60); continue
            bot_state.bind_worker(worker_key, account_data)
            await run_account_worker(account_data, uid)
            print_warning(f"Session finished for {uid}. Reconnecting in 30s...")
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            print_warning(f"Worker for {uid} stopped.")
            try: bot_state.update_status(str(uid), "OFFLINE")
            except Exception: pass
            break
        except Exception as e:
            print_error(f"Error for UID {uid}: {type(e).__name__} -> {e}. Retrying in 30s...")
            await asyncio.sleep(30)

# ==================== CREATE (SLOW) ====================
_creating_lock = asyncio.Lock()
creating_flag = {"v": False}

async def create_accounts(region: str, count: int, chat_id: int, prefix: str = "JXE"):
    region = region.upper()
    if region not in ("BD", "IND"):
        await tb.send_message(chat_id, "❌ Only BD or IND supported."); return
    async with _creating_lock:
        if creating_flag["v"]:
            await tb.send_message(chat_id, "⚠️ Creation already in progress."); return
        creating_flag["v"] = True
    try:
        await tb.send_message(
            chat_id,
            f"🚀 Creating {count} *{region}* guest accounts (slow mode)...",
            parse_mode="Markdown"
        )
        loop = asyncio.get_running_loop()
        accounts = []

        for i in range(count):
            print_info(f"[CREATE] {i+1}/{count} — region={region}")
            prog = []
            def _cb(m):
                msg = str(m); prog.append(msg)
                try: print(f"[GEN] {msg}", flush=True)
                except Exception: pass

            try:
                batch = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: AccountGenerator.generate_batch(
                            count=1, region=region, prefix=prefix,
                            active_mode=True, callback=_cb
                        )
                    ),
                    timeout=180.0
                )
            except asyncio.TimeoutError:
                print_error(f"[CREATE] {i+1}/{count} timeout")
                if i < count - 1: await asyncio.sleep(CREATE_BETWEEN_ACCOUNTS)
                continue
            except Exception as e:
                print_error(f"[CREATE] {i+1}/{count} error: {e}")
                if i < count - 1: await asyncio.sleep(CREATE_BETWEEN_ACCOUNTS)
                continue

            if batch:
                accounts.extend(batch)
                print_success(f"[CREATE] {i+1}/{count} done — total {len(accounts)}")

            if i < count - 1:
                delay = random.uniform(CREATE_BETWEEN_ACCOUNTS - 2, CREATE_BETWEEN_ACCOUNTS + 3)
                print_info(f"[CREATE] pausing {delay:.1f}s before next...")
                await asyncio.sleep(delay)

        if not accounts:
            await tb.send_message(chat_id, "❌ Generation failed (all)."); return

        lines = []
        for a in accounts:
            uid_s = str(a["uid"])
            ak_val = a.get("aes_ak")
            if isinstance(ak_val, str) and len(ak_val) == 32:
                ak_hex = ak_val
                try: ak_bytes = bytes.fromhex(ak_val)
                except Exception: ak_bytes = AES_KEY
            elif isinstance(ak_val, (bytes, bytearray)):
                ak_bytes = bytes(ak_val); ak_hex = ak_bytes.hex()
            else:
                ak_bytes = AES_KEY; ak_hex = ak_bytes.hex()
            iv_val = a.get("iv_i")
            if isinstance(iv_val, str) and len(iv_val) == 32:
                iv_hex = iv_val
                try: iv_bytes = bytes.fromhex(iv_val)
                except Exception: iv_bytes = AES_IV
            elif isinstance(iv_val, (bytes, bytearray)):
                iv_bytes = bytes(iv_val); iv_hex = iv_bytes.hex()
            else:
                iv_bytes = AES_IV; iv_hex = iv_bytes.hex()
            entry = {
                "uid": uid_s, "password": str(a["password"]),
                "account_id": str(a.get("account_id") or uid_s),
                "nickname": str(a.get("name") or a.get("nickname") or f"JXE_{uid_s[-4:]}"),
                "region": region,
                "level": int(a.get("level", 2) or 2),
                "exp": int(a.get("exp", 48) or 48),
                "likes": 0,
                "token": a.get("jwt_token") or a.get("token"),
                "server_url": a.get("server_url"),
                "functional_addrs": a.get("functional_addrs"),
                "informational_addrs": a.get("informational_addrs"),
                "access_token": a.get("access_token"),
                "aes_ak": ak_hex, "iv_i": iv_hex,
                "server_time": int(a.get("server_time") or time.time()),
                "release_version": "OB56",
                "client_version": CLIENT_VERSION,
                "client_version_code": CLIENT_VERSION_CODE,
                "auth_type": "guest",
                "auth_uid": uid_s,
                "auth_password": str(a["password"]),
            }
            await _save_account_entry(entry)
            cache_set(uid_s, entry)
            bot_state.register_account(
                uid=entry["account_id"], nickname=entry["nickname"],
                region=region, level=entry["level"], exp=entry["exp"],
                likes=0, token=entry.get("token"), auth_uid=uid_s,
            )
            lines.append(f"`{uid_s}` | `{a['password']}` | `{entry['nickname']}` | lvl {entry['level']} | {region}")

        await tb.send_message(chat_id, "✅ Created (slow):\n" + "\n".join(lines), parse_mode="Markdown")

        for idx, a in enumerate(accounts):
            uid_s = str(a["uid"])
            task = asyncio.create_task(
                account_loop_guest(uid_s, str(a["password"]), region_override=region)
            )
            bot_state.account_workers[uid_s] = task
            if idx < len(accounts) - 1:
                print_info("[CREATE] waiting 20s before next worker...")
                await asyncio.sleep(20)

    except Exception as e:
        await tb.send_message(chat_id, f"❌ Error: {type(e).__name__}: {e}")
    finally:
        creating_flag["v"] = False

# ==================== TELEGRAM COMMANDS ====================
@tb.message_handler(commands=["start"])
@_owner_only
async def cmd_start(message):
    txt = (
        "👑 *JXE BR GLORY BOT* — Owner Only\n\n"
        "`/create <BD|IND> <count>` — guest accounts create (slow) + auto launch\n"
        "`/accounts` — all accounts list\n"
        "`/level <uid>` — account level/exp/matches\n"
        "`/glory` — total glory summary\n"
        "`/status` — workers + active matches\n"
        "`/pause <uid>` / `/resume <uid>`\n"
        "`/pauseall` / `/resumeall`\n"
        "`/stop <uid>` / `/restart <uid>`\n"
        "`/id` — owner id\n"
        "`/logs` — last logs\n"
    )
    await tb.reply_to(message, txt, parse_mode="Markdown")

@tb.message_handler(commands=["id"])
@_owner_only
async def cmd_id(message):
    await tb.reply_to(message, f"Owner ID: `{message.from_user.id}`", parse_mode="Markdown")

@tb.message_handler(commands=["create"])
@_owner_only
async def cmd_create(message):
    parts = (message.text or "").split()
    if len(parts) < 3:
        await tb.reply_to(message, "Usage: /create <BD|IND> <count>"); return
    region = parts[1].upper()
    try: count = int(parts[2])
    except Exception:
        await tb.reply_to(message, "Count must be a number (1-10)."); return
    count = max(1, min(10, count))
    asyncio.create_task(create_accounts(region, count, message.chat.id))

@tb.message_handler(commands=["accounts"])
@_owner_only
async def cmd_accounts(message):
    accs = _load_accounts_file()
    if not accs:
        await tb.reply_to(message, "No accounts saved."); return
    lines = ["📋 Accounts:"]
    for a in accs[-50:]:
        uid_s = a.get("uid")
        live = bot_state.get_account(uid_s) or {}
        lines.append(f"`{uid_s}` | {a.get('region','?')} | {live.get('nickname') or a.get('nickname','?')} | lvl {live.get('level', a.get('level',1))} | matches {live.get('matches',0)} | {live.get('status','OFFLINE')}")
    await tb.reply_to(message, "\n".join(lines), parse_mode="Markdown")

@tb.message_handler(commands=["level"])
@_owner_only
async def cmd_level(message):
    parts = (message.text or "").split()
    if len(parts) < 2:
        await tb.reply_to(message, "Usage: /level <uid>"); return
    uid = parts[1]
    live = bot_state.get_account(uid)
    if not live:
        await tb.reply_to(message, "Account not found."); return
    txt = (f"📈 `{uid}`\nNickname: {live.get('nickname')}\nRegion: {live.get('region')}\n"
           f"Level: {live.get('level')}\nEXP: {live.get('exp')} (gained {live.get('gained_exp',0)})\n"
           f"Matches: {live.get('matches',0)}\nStatus: {live.get('status')}")
    await tb.reply_to(message, txt, parse_mode="Markdown")

@tb.message_handler(commands=["glory"])
@_owner_only
async def cmd_glory(message):
    g = _load_glory()
    accs = list(bot_state.accounts.values())
    total_matches = sum(int(a.get("matches", 0) or 0) for a in accs)
    await tb.reply_to(message, f"🏆 *Glory*\nTotal glory: `{g}`\nTotal matches (all): `{total_matches}`\nAccounts: `{len(accs)}`", parse_mode="Markdown")

@tb.message_handler(commands=["status"])
@_owner_only
async def cmd_status(message):
    accs = list(bot_state.accounts.values())
    online = sum(1 for a in accs if any(k in str(a.get("status","")).upper() for k in ("ONLINE","IN_MATCH","SEARCHING","CONNECTING")))
    active_m = await _get_total_match_count()
    uptime = int(time.time() - bot_state.start_time)
    txt = (f"📡 *Status*\nAccounts: `{len(accs)}`\nOnline: `{online}`\n"
           f"Active matches: `{active_m}`\nTotal matches: `{bot_state.total_matches}`\n"
           f"Started: `{bot_state.matches_started}`\nUptime: `{uptime}s`")
    await tb.reply_to(message, txt, parse_mode="Markdown")

@tb.message_handler(commands=["pause"])
@_owner_only
async def cmd_pause(message):
    parts = (message.text or "").split()
    if len(parts) < 2: await tb.reply_to(message, "Usage: /pause <uid>"); return
    bot_state.toggle_pause(parts[1])
    await tb.reply_to(message, f"⏸ Toggled pause `{parts[1]}`", parse_mode="Markdown")

@tb.message_handler(commands=["resume"])
@_owner_only
async def cmd_resume(message):
    parts = (message.text or "").split()
    if len(parts) < 2: await tb.reply_to(message, "Usage: /resume <uid>"); return
    bot_state.toggle_pause(parts[1])
    await tb.reply_to(message, f"▶️ Toggled `{parts[1]}`", parse_mode="Markdown")

@tb.message_handler(commands=["pauseall"])
@_owner_only
async def cmd_pauseall(message):
    for u in list(bot_state.accounts.keys()): bot_state.toggle_pause(u, True)
    await tb.reply_to(message, "⏸ All paused.")

@tb.message_handler(commands=["resumeall"])
@_owner_only
async def cmd_resumeall(message):
    for u in list(bot_state.accounts.keys()): bot_state.toggle_pause(u, False)
    await tb.reply_to(message, "▶️ All resumed.")

@tb.message_handler(commands=["stop"])
@_owner_only
async def cmd_stop(message):
    parts = (message.text or "").split()
    if len(parts) < 2: await tb.reply_to(message, "Usage: /stop <uid>"); return
    uid = parts[1]
    t = bot_state.account_workers.get(uid)
    if t and not t.done():
        t.cancel(); await tb.reply_to(message, f"🛑 Stopped `{uid}`", parse_mode="Markdown")
    else: await tb.reply_to(message, "No worker for that UID.")

@tb.message_handler(commands=["restart"])
@_owner_only
async def cmd_restart(message):
    parts = (message.text or "").split()
    if len(parts) < 2: await tb.reply_to(message, "Usage: /restart <uid>"); return
    uid = parts[1]
    accs = _load_accounts_file()
    rec = next((a for a in accs if str(a.get("uid")) == uid), None)
    if not rec: await tb.reply_to(message, "Account not found."); return
    t = bot_state.account_workers.get(uid)
    if t and not t.done(): t.cancel()
    task = asyncio.create_task(account_loop_guest(uid, str(rec.get("password")), region_override=rec.get("region")))
    bot_state.account_workers[uid] = task
    await tb.reply_to(message, f"♻️ Restarted `{uid}`", parse_mode="Markdown")

@tb.message_handler(commands=["logs"])
@_owner_only
async def cmd_logs(message):
    logs = bot_state.logs[-30:]
    txt = "\n".join(f"[{l.get('time')}] {l.get('message')}" for l in logs) or "No logs."
    await tb.reply_to(message, txt[:4000])

# ==================== MAIN ====================
async def _set_commands():
    cmds = [
        BotCommand("start", "menu"),
        BotCommand("create", "create accounts <BD|IND> <count>"),
        BotCommand("accounts", "list accounts"),
        BotCommand("level", "account level info"),
        BotCommand("glory", "glory summary"),
        BotCommand("status", "bot status"),
        BotCommand("pause", "pause uid"),
        BotCommand("resume", "resume uid"),
        BotCommand("pauseall", "pause all"),
        BotCommand("resumeall", "resume all"),
        BotCommand("stop", "stop uid"),
        BotCommand("restart", "restart uid"),
        BotCommand("logs", "recent logs"),
        BotCommand("id", "owner id"),
    ]
    try: await tb.set_my_commands(cmds)
    except Exception as e: print_warning(f"set commands: {e}")

async def main():
    print_colored("=" * 60, Colors.CYAN)
    print_colored("    JXE BR GLORY — Telegram Bot (Owner Only)", Colors.GREEN)
    print_colored("=" * 60, Colors.CYAN)
    print_info(f"Client Version: {CLIENT_VERSION}")
    print_info(f"guest_generator loaded: {_HAS_GUEST_GEN}")
    print_info(f"Owner ID: {OWNER_ID}")
    print_info(f"StartMatch interval: {START_MATCH_INTERVAL}s (anti-ban slow)")
    print_info(f"Gameplay: fire + move + position sync (anti-AFK)")
    print_colored("=" * 60, Colors.CYAN)

    await _set_commands()
    try:
        await tb.infinity_polling(timeout=30)
    except (KeyboardInterrupt, asyncio.CancelledError):
        print_warning("\n[STOP] Shutting down...")
        workers = list(bot_state.account_workers.values())
        for t in workers: t.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        print_success("Shutdown complete.")
    finally:
        await client.aclose()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print_warning("\nStopped by user.")
