"""Watchlist: vendors added by GSTIN, with their latest GST status and a daily history.

Stored in data/watchlist.json. A vendor is "due" when it has not been checked since the most
recent 08:00 (local time). The portal needs a CAPTCHA per check, so checks are completed by a
person; this module only records results and works out what is due.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .gst_status import UNKNOWN, GstStatus
from .validation import is_valid_gstin_format

PATH = Path(__file__).resolve().parent.parent / "data" / "watchlist.json"
SCHEDULE_HOUR = 8
HISTORY_DAYS = 30
MAX_VENDORS = 200
PENDING = "Pending"

_lock = threading.RLock()


# ---- schedule ----
def _at_schedule(day: datetime) -> datetime:
    return day.replace(hour=SCHEDULE_HOUR, minute=0, second=0, microsecond=0)


def latest_run(now: datetime) -> datetime:
    """The most recent 08:00 that has already happened."""
    t = _at_schedule(now)
    return t if now >= t else t - timedelta(days=1)


def next_run(now: datetime) -> datetime:
    t = _at_schedule(now)
    return t if now < t else t + timedelta(days=1)


def is_due(entry: dict, now: datetime) -> bool:
    last = entry.get("last_checked")
    return not last or datetime.fromisoformat(last) < latest_run(now)


# ---- storage ----
def _load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"vendors": []}
    except json.JSONDecodeError:
        os.replace(PATH, PATH.with_suffix(".bad.json"))  # keep the damaged file, start clean
        return {"vendors": []}


def _save(db: dict) -> None:
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, indent=1), encoding="utf-8")
    os.replace(tmp, PATH)


def _norm(gstin: str) -> str:
    return (gstin or "").strip().upper()


# ---- operations ----
def add(gstin: str, now: datetime | None = None) -> tuple[dict, bool]:
    """Add a GSTIN. Returns (entry, created). Raises ValueError for a bad GSTIN or a full list."""
    gstin = _norm(gstin)
    if not is_valid_gstin_format(gstin):
        raise ValueError("That is not a valid GSTIN (format or checksum fails).")
    now = now or datetime.now()
    with _lock:
        db = _load()
        for v in db["vendors"]:
            if v["gstin"] == gstin:
                return v, False
        if len(db["vendors"]) >= MAX_VENDORS:
            raise ValueError(f"The watchlist is full ({MAX_VENDORS} vendors).")
        entry = {"gstin": gstin, "added_at": now.isoformat(timespec="seconds"), "legal_name": "", "trade_name": "",
                 "status": PENDING, "last_checked": None, "last_error": "", "history": []}
        db["vendors"].append(entry)
        _save(db)
        return entry, True


def remove(gstin: str) -> bool:
    gstin = _norm(gstin)
    with _lock:
        db = _load()
        kept = [v for v in db["vendors"] if v["gstin"] != gstin]
        if len(kept) == len(db["vendors"]):
            return False
        _save({**db, "vendors": kept})
        return True


def record(gstin: str, result: GstStatus, now: datetime | None = None) -> dict | None:
    """Store a portal result for a watched GSTIN. An unconfirmed result keeps the vendor due."""
    gstin = _norm(gstin)
    now = now or datetime.now()
    with _lock:
        db = _load()
        entry = next((v for v in db["vendors"] if v["gstin"] == gstin), None)
        if entry is None:
            return None
        if result.status == UNKNOWN:
            entry["last_error"] = result.error or "Could not confirm the status"
        else:
            entry.update(status=result.status, legal_name=result.legal_name or entry["legal_name"],
                         trade_name=result.trade_name or entry["trade_name"],
                         last_checked=now.isoformat(timespec="seconds"), last_error="")
            today = now.date().isoformat()
            hist = [h for h in entry["history"] if h["date"] != today]
            hist.append({"date": today, "status": result.status})
            entry["history"] = hist[-HISTORY_DAYS:]
        _save(db)
        return entry


def snapshot(now: datetime | None = None) -> dict:
    """Everything the dashboard needs: vendors (with a 'due' flag), schedule and counts."""
    now = now or datetime.now()
    with _lock:
        vendors = [{**v, "due": is_due(v, now)} for v in _load()["vendors"]]
    checked = [v for v in vendors if v["status"] != PENDING]
    return {
        "vendors": vendors,
        "schedule": {"hour": SCHEDULE_HOUR, "next_run": next_run(now).isoformat(timespec="minutes"),
                     "last_run": latest_run(now).isoformat(timespec="minutes")},
        "summary": {
            "total": len(vendors),
            "active": sum(1 for v in checked if v["status"] == "Active"),
            "not_active": sum(1 for v in checked if v["status"] != "Active"),
            "pending": len(vendors) - len(checked),
            "due": sum(1 for v in vendors if v["due"]),
        },
    }
