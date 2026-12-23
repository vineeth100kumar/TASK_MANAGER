"""
day_rhythm.py - when you really sleep and wake, learned from Day Sense's own state changes.

Each night keeps one sleep start and one wake time (minutes; a start after
midnight counts as past 24:00 so 01:30 sorts after 23:00). The last 28 nights
are kept in the metadata table; nothing else is stored. From 5 nights, your
sleep window is the earlier fifth of your sleep starts to your median wake, per
kind of night (weeknight, or Friday/Saturday night), so a run of 3 AM nights
moves it within days. No "good night" is needed.

Everything except load/save is pure.
"""

import datetime
import json
import os
import sqlite3
from typing import Any, List, Optional, Tuple

KEY = "daySenseNights"
KEEP = 28
MIN_NIGHTS = 5
MORNING_HOUR = 12          # a wake before noon belongs to the night before


def night_of(now: datetime.datetime) -> datetime.date:
    """The night a moment belongs to: before noon it is the night that began yesterday."""
    return (now - datetime.timedelta(days=1)).date() if now.hour < MORNING_HOUR else now.date()


def minutes(now: datetime.datetime) -> int:
    m = now.hour * 60 + now.minute
    return m + 1440 if now.hour < MORNING_HOUR else m


def record_sleep(nights: List[dict], now: datetime.datetime) -> List[dict]:
    """You fell asleep: the first start of each night counts. Pure."""
    night = night_of(now).isoformat()
    if any(n["night"] == night for n in nights):
        return nights
    return sorted(nights + [{"night": night, "sleep": minutes(now), "wake": None}], key=lambda n: n["night"])[-KEEP:]


def record_wake(nights: List[dict], now: datetime.datetime) -> List[dict]:
    """You woke (before noon): the latest wake of the night counts. Pure."""
    if now.hour >= MORNING_HOUR:
        return nights
    night = night_of(now).isoformat()
    return [{**n, "wake": minutes(now)} if n["night"] == night else n for n in nights]


def _weekend(n: dict) -> bool:
    return datetime.date.fromisoformat(n["night"]).weekday() in (4, 5)


def window(nights: List[dict], now: datetime.datetime) -> Optional[Tuple[int, int]]:
    """(start, end) of tonight's sleep window as minutes from midnight (end may be before start: it wraps),
    or None before 5 nights with a sleep and a wake. Pure."""
    full = [n for n in nights if n.get("sleep") is not None and n.get("wake") is not None]
    if len(full) < MIN_NIGHTS:
        return None
    tonight = _weekend({"night": night_of(now if now.hour >= MORNING_HOUR else now).isoformat()})
    same = [n for n in full if _weekend(n) == tonight]
    use = same if len(same) >= 3 else full
    starts = sorted(n["sleep"] for n in use)
    wakes = sorted(n["wake"] for n in use)
    start = starts[(len(starts) - 1) // 5]          # the earlier fifth
    end = wakes[len(wakes) // 2]
    return start % 1440, end % 1440


def label(nights: List[dict], now: datetime.datetime) -> str:
    """"01:10 to 09:30", or "" before 5 nights. Pure."""
    w = window(nights, now)
    return f"{w[0] // 60:02d}:{w[0] % 60:02d} to {w[1] // 60:02d}:{w[1] % 60:02d}" if w else ""


# --- Storage ---

def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def load() -> List[dict]:
    path = _db()
    if not os.path.exists(path):
        return []
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (KEY,)).fetchone()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    try:
        data: Any = json.loads(row[0]) if row else []
    except ValueError:
        return []
    return [n for n in data if isinstance(n, dict) and "night" in n and "sleep" in n] if isinstance(data, list) else []


def save(nights: List[dict]) -> None:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (KEY, json.dumps(nights)))
        conn.commit()
    finally:
        conn.close()


def learned(now: datetime.datetime) -> bool:
    return window(load(), now) is not None
