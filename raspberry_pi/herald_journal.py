"""
herald_journal.py - when you were home, and what Herald makes of it.

The journal is a short list of trips (left, back) kept in the metadata table.
From it come the presence card in Sage (a 24-hour bar per day) and the small
"memory" Herald uses in its lines ("third late return this week"). Everything
here except load/save is pure.
"""

import datetime
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional, Set

KEY = "heraldJournal"
MIN_TRIP_S = 120      # shorter than this is a blip
KEEP_DAYS = 30
LATE_FROM_HOUR = 23     # a late return is at 23:00 or later ...
LATE_UNTIL_HOUR = 4     # ... or before 04:00 (a "night" runs 04:00 to 04:00)
LATE_MIN_AWAY_S = 1800  # ... but only after a real absence, not a Bluetooth flap
LATE_PAST_USUAL_MIN = 90   # late = the night's final return this far past your own usual
LATE_MIN_NIGHTS = 14       # nothing is called late before this many nights are known

_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
_ORDINALS = {2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh"}


def _number(n: int) -> str:
    return _WORDS[n] if 0 <= n < len(_WORDS) else str(n)


def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def load() -> dict:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (KEY,)).fetchone()
    finally:
        conn.close()
    try:
        j = json.loads(row[0]) if row else {}
    except ValueError:
        j = {}
    return j if isinstance(j, dict) and isinstance(j.get("trips", []), list) else {}


def save(j: dict) -> None:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (KEY, json.dumps(j)))
        conn.commit()
    finally:
        conn.close()


def leave(j: dict, ts: float) -> dict:
    """You've left. A second leave while a trip is open (the Leave button, then Bluetooth dropping) is ignored. Pure."""
    j = dict(j)
    trips = [dict(t) for t in j.get("trips", [])]
    j.setdefault("since", ts)
    if trips and trips[-1].get("in") is None:
        return {**j, "trips": trips}
    trips.append({"out": ts, "in": None})
    cutoff = ts - KEEP_DAYS * 86400
    j["trips"] = [t for t in trips if (t.get("in") or t["out"]) >= cutoff]
    return j


def arrive(j: dict, ts: float) -> dict:
    """You're back: close the open trip. Pure."""
    j = dict(j)
    trips = [dict(t) for t in j.get("trips", [])]
    j.setdefault("since", ts)
    if trips and trips[-1].get("in") is None:
        trips[-1]["in"] = ts
        if ts - float(trips[-1]["out"]) < MIN_TRIP_S:
            trips.pop()          # a Bluetooth blip, not a trip
    j["trips"] = trips
    return j


def is_out(j: dict) -> bool:
    trips = j.get("trips") or []
    return bool(trips) and trips[-1].get("in") is None


def _minutes(ts: float, day: datetime.date, tz: datetime.tzinfo) -> float:
    start = datetime.datetime.combine(day, datetime.time(0), tzinfo=tz)
    return (datetime.datetime.fromtimestamp(ts, tz) - start).total_seconds() / 60


def day_report(j: dict, day: datetime.date, tz: datetime.tzinfo, now: float) -> dict:
    """One day: the stretches you were out (minutes from midnight) and how long you were home. Pure."""
    since = j.get("since")
    known_from = max(0.0, _minutes(since, day, tz)) if since else 1440.0
    known_to = min(1440.0, _minutes(now, day, tz))
    segs: List[List[int]] = []
    for t in j.get("trips", []):
        s = _minutes(t["out"], day, tz)
        e = _minutes(t["in"] if t.get("in") else now, day, tz)
        s, e = max(s, known_from), min(e, known_to)
        if e > s:
            segs.append([int(s), int(e)])
    known = max(0.0, known_to - known_from)
    away = sum(e - s for s, e in segs)
    return {"day": day.isoformat(), "known": known > 0, "from": int(known_from), "to": int(known_to),
            "out": segs, "awayMin": int(away), "homeMin": int(max(0.0, known - away))}


def report(j: dict, tz: datetime.tzinfo, now: float, days: int = 7) -> dict:
    today = datetime.datetime.fromtimestamp(now, tz).date()
    rows = [day_report(j, today - datetime.timedelta(days=n), tz, now) for n in range(days - 1, -1, -1)]
    return {"days": rows, "out": is_out(j), "since": j.get("since"), "late": late_returns(j, tz, now)}


def final_returns(j: dict, tz: datetime.tzinfo) -> Dict[datetime.date, int]:
    """night -> minutes of the LAST return of that night (past midnight = +1440), for returns between
    18:00 and 04:00 after a real absence. Dinner, out again, back at midnight is one night. Pure."""
    out: Dict[datetime.date, int] = {}
    for t in j.get("trips", []):
        back = t.get("in")
        if not back or back - float(t["out"]) < LATE_MIN_AWAY_S:
            continue
        when = datetime.datetime.fromtimestamp(back, tz)
        if when.hour >= 18 or when.hour < LATE_UNTIL_HOUR:
            night = (when - datetime.timedelta(hours=LATE_UNTIL_HOUR)).date()
            minutes = when.hour * 60 + when.minute + (1440 if when.hour < 12 else 0)
            out[night] = max(out.get(night, 0), minutes)
    return out


def _weekend_night(night: datetime.date) -> bool:
    return night.weekday() in (4, 5)


def late_returns(j: dict, tz: datetime.tzinfo, now: float, days: int = 7) -> int:
    """How many nights in the last `days` your final return was 90+ minutes after YOUR usual final return
    for that kind of night (weeknight or Friday/Saturday) and after 23:00. Only finished nights count, and
    nothing is late before 14 nights are known. Pure."""
    finals = final_returns(j, tz)
    if len(finals) < LATE_MIN_NIGHTS:
        return 0
    today = (datetime.datetime.fromtimestamp(now, tz) - datetime.timedelta(hours=LATE_UNTIL_HOUR)).date()
    late = 0
    for night, minutes in finals.items():
        if night >= today or (today - night).days > days:
            continue
        same = sorted(m for n, m in finals.items() if n != night and _weekend_night(n) == _weekend_night(night))
        if len(same) < 3:
            same = sorted(m for n, m in finals.items() if n != night)
        usual = same[len(same) // 2]
        if minutes >= usual + LATE_PAST_USUAL_MIN and minutes >= LATE_FROM_HOUR * 60:
            late += 1
    return late


def closed_streak(done_days: Set[str], today: datetime.date) -> int:
    """Days running (ending today, or yesterday if today has none yet) with at least one task closed. Pure."""
    day = today if today.isoformat() in done_days else today - datetime.timedelta(days=1)
    n = 0
    while day.isoformat() in done_days:
        n += 1
        day -= datetime.timedelta(days=1)
    return n


def memory_remark(late: int, streak: int, call_me: str = "") -> str:
    """One short remark about a pattern worth mentioning, or "". Pure.
    Late returns win over streaks; it takes three late nights in a week to be a pattern, and a short streak is not one."""
    name = f", {call_me}" if call_me else ""
    if late >= 3:
        ordinal = _ORDINALS.get(late, f"{late}th")
        return f"That is the {ordinal} late return this week{name}."
    if streak >= 3:
        return f"{_number(streak).capitalize()} days running with something closed{name}. Rather good."
    return ""
