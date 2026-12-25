# -*- coding: utf-8 -*-
"""
Text-file account store.

Format: one account per line ->  uid:password
Lines starting with # are comments, blank lines are ignored.

Files live in config.ACCOUNTS_DIR:
    account_BD.txt   -> BD / ME / PK / RU / ID  (same Garena server family)
    account_IND.txt  -> IND
    account_US.txt   -> BR / US / SAC / NA

Legacy names from the zips (account_bd.txt, account_ind.txt, account_br.txt)
are imported automatically on first use, so nothing gets lost.
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import config

UID_RE = re.compile(r"^\d{5,20}$")

# region -> storage family
REGION_FAMILY = {
    "BD": "BD", "ME": "BD", "PK": "BD", "RU": "BD", "ID": "BD",
    "IND": "IND", "IN": "IND",
    "BR": "US", "US": "US", "SAC": "US", "NA": "US",
}

# legacy file names seen in the uploaded projects
LEGACY_FILES = {
    "BD": ["account_bd.txt", "accounts_bd.txt"],
    "IND": ["account_ind.txt", "accounts_ind.txt"],
    "US": ["account_br.txt", "account_us.txt", "accounts_br.txt"],
}

_LOCK = threading.RLock()


def normalize_region(region: str) -> str:
    reg = str(region or "").strip().upper()
    if reg in ("IN", "INDIA"):
        reg = "IND"
    if reg in ("BR", "US", "SAC", "NA"):
        return reg
    return reg or "BD"


def family_of(region: str) -> str:
    return REGION_FAMILY.get(normalize_region(region), "BD")


def file_name(region: str) -> str:
    return f"account_{family_of(region)}.txt"


def file_path(region: str) -> Path:
    return Path(config.ACCOUNTS_DIR) / file_name(region)


def _parse_line(line: str) -> Optional[Tuple[str, str]]:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if ":" not in line:
        return None
    uid, _, password = line.partition(":")
    uid = uid.strip().split()[-1] if uid.strip() else ""
    password = password.strip()
    if not UID_RE.match(uid) or not password:
        return None
    return uid, password


def _ensure_legacy_imported() -> None:
    """Copy old txt files from the project root into ACCOUNTS_DIR once."""
    root = Path(config.BASE_DIR)
    for fam, names in LEGACY_FILES.items():
        target = Path(config.ACCOUNTS_DIR) / f"account_{fam}.txt"
        if target.exists() and target.stat().st_size > 0:
            continue
        for name in names:
            src = root / name
            if src.exists() and src.is_file():
                try:
                    target.write_text(src.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8")
                except Exception:
                    pass
                break


def _read_raw(region: str) -> List[str]:
    _ensure_legacy_imported()
    path = file_path(region)
    if not path.exists():
        return []
    try:
        return path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []


def _write_raw(region: str, lines: Sequence[str]) -> None:
    path = file_path(region)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    os.replace(tmp, path)


def list_accounts(region: str, limit: int = 0) -> List[Dict[str, str]]:
    """Return [{'uid':..., 'password':...}] for a region family."""
    out: List[Dict[str, str]] = []
    for line in _read_raw(region):
        parsed = _parse_line(line)
        if parsed:
            out.append({"uid": parsed[0], "password": parsed[1]})
            if limit and len(out) >= limit:
                break
    return out


def count(region: str) -> int:
    return len(list_accounts(region))


def add_accounts(region: str, entries: Iterable[object], source: str = "manual") -> Dict[str, int]:
    """
    Add accounts. `entries` may contain:
      - "uid:password" strings
      - {"uid": ..., "password": ...} dicts
      - (uid, password) tuples

    Returns {"added": n, "duplicate": n, "invalid": n, "file": path}
    """
    added = duplicate = invalid = 0
    with _LOCK:
        existing = list_accounts(region)
        seen = {a["uid"] for a in existing}
        new_lines: List[str] = []
        for item in entries:
            uid = password = ""
            if isinstance(item, str):
                parsed = _parse_line(item)
                if parsed:
                    uid, password = parsed
            elif isinstance(item, dict):
                uid = str(item.get("uid") or item.get("UID") or item.get("id") or "").strip()
                password = str(item.get("password") or item.get("pass") or "").strip()
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                uid, password = str(item[0]).strip(), str(item[1]).strip()

            if not UID_RE.match(uid) or not password or (":" in password):
                invalid += 1
                continue
            if uid in seen:
                duplicate += 1
                continue
            seen.add(uid)
            new_lines.append(f"{uid}:{password}")
            added += 1

        if new_lines:
            raw = _read_raw(region)
            if raw and not raw[-1].strip():
                raw = raw[:-1]
            raw.extend(new_lines)
            _write_raw(region, raw)
            try:
                (Path(config.DATA_DIR) / "add_log.txt").open("a", encoding="utf-8").write(
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')} +{added} source={source} region={region} family={family_of(region)}\n"
                )
            except Exception:
                pass

    return {"added": added, "duplicate": duplicate, "invalid": invalid, "file": str(file_path(region))}


def remove_account(region: str, uid: str) -> bool:
    uid = str(uid).strip()
    with _LOCK:
        raw = _read_raw(region)
        kept: List[str] = []
        removed = False
        for line in raw:
            parsed = _parse_line(line)
            if parsed and parsed[0] == uid:
                removed = True
                continue
            kept.append(line)
        if removed:
            _write_raw(region, kept)
        return removed


def parse_bulk_text(text: str) -> List[str]:
    """Accept 'uid:pass', 'uid pass', 'uid|pass' lines and strip noise."""
    out: List[str] = []
    for raw in str(text or "").replace("\r", "\n").split("\n"):
        line = raw.strip().strip(",;")
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            out.append(line)
            continue
        parts = re.split(r"[\s|,;]+", line)
        if len(parts) >= 2 and UID_RE.match(parts[0]):
            out.append(f"{parts[0]}:{parts[1]}")
    return out


def summary() -> Dict[str, int]:
    return {fam: count(fam) for fam in ("BD", "IND", "US")}
