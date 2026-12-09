"""
herald_quiet.py - "keep quiet", sleep mode, the learned bedtime and the catch-up line.

Beside the fixed quiet hours (speaker.in_quiet), Herald has a state kept in the
metadata table:

- quiet: said by you at any time ("shh", "quiet for an hour", "quiet till 6").
  An explicit time ends exactly then. With none it is 60 minutes; at the end
  Herald does not speak, it sends a silent push "Still keep Herald quiet?" and
  carries on another 60 minutes (4 hours at most). It ends at once when you
  leave and come back, or say "you can talk now".
- sleep: "good night", "I'm going to bed", "sleep mode on". Ends when a LUMO
  alarm rings, at your first command after 05:00, when you leave, or on
  "sleep mode off" / "good morning".
- soft: from 30 minutes before your learned bedtime (the median of the last 14
  sleep starts, once there are 5) until 2 hours after it, only calls speak.
- catch-up: what was held is counted by kind and sender, never by content, and
  said as one short line when the quiet ends.

Everything here except load/save/change is pure (times are datetimes or epoch s).
"""

import datetime
import json
import os
import re
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

KEY = "heraldQuiet"
BED_KEY = "heraldBedtimes"
DEFAULT_MINUTES = 60
CAP_MINUTES = 240            # an open-ended quiet never runs past this, whatever you answer
SLEEP_MAX_S = 14 * 3600      # a sleep nobody ended (no alarm, no command) lets go after this
MORNING_HOUR = 5             # your first command after this ends sleep
BED_KEEP = 14
BED_MIN_NIGHTS = 5
SOFT_BEFORE_MIN = 30
SOFT_AFTER_MIN = 120
CATCHUP_DELAY_S = 2.0
CATCHUP_AFTER_ALARM_S = 900.0   # the wake-up briefing says it sooner; this is the fallback
REPEAT_CALL_S = 180.0

_lock = threading.Lock()

EMPTY: Dict[str, Any] = {"mode": "normal", "started": 0.0, "until": 0.0, "auto": False, "left": False,
                         "held": {}, "endedAt": 0.0, "endedMode": "", "endedBy": ""}

# --- What you say ---

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
          "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "fifty": 50, "sixty": 60,
          "ninety": 90}
_NUM = r"\d{1,3}|an?|" + "|".join(sorted(_WORDS, key=len, reverse=True))
_NOT_HERALD = re.compile(r"\b(?:music|song|songs|spotify|volume|alarm|timer|stopwatch|ring|clock|lights?)\b")
_QUIET_OFF = re.compile(r"\byou can (?:talk|speak|chat) (?:now|again)\b|\b(?:talk|speak) again\b|^(?:i'?m|i am) back\b|\bquiet (?:mode )?off\b"
                        r"|\b(?:end|stop|cancel) (?:the )?quiet\b|\bstop being quiet\b")
_QUIET_ON = re.compile(r"\b(?:keep|be|stay)(?: it| the (?:house|place|room))? (?:quiet|silent)\b|^(?:shh+|sh+|shush|hush|silence)\b|\bshh+\b"
                       r"|\b(?:don'?t|do not|stop|no more) (?:talk|talking|speak|speaking|say anything|announce|announcing)\b|\bquiet (?:mode|please|for|till|until|til)\b|^quiet$")
_SLEEP_OFF = re.compile(r"\bsleep mode off\b|\b(?:end|stop|cancel|turn off) sleep mode\b|^(?:i'?m|i am) (?:up|awake)\b")
_SLEEP_ON = re.compile(r"\bsleep mode(?: on)?\b|\b(?:going|off|heading) to (?:bed|sleep)\b|\btime (?:for|to go to) bed\b|^(?:good ?night|night night)(?: sage| herald)?$")
_FOR = re.compile(rf"\b(?:for|in)\s+(?:(?P<half>half an hour|half hour)|(?P<n>{_NUM})\s*(?P<u>hours?|hrs?|minutes?|mins?))\b")
_UNTIL = re.compile(r"\b(?:till|until|til)\s+(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a ?m|p ?m)?\b")


def _say(raw: str) -> str:
    t = " " + (raw or "").lower().replace("’", "'") + " "
    t = re.sub(r"[^a-z0-9:' ]", " ", t)
    t = re.sub(r"\b(?:hey|ok|okay|please|sage|herald|can you|could you|will you|just|now please)\b", " ", t)
    t = re.sub(r"\bforty five\b", "45", t)
    return re.sub(r"\s+", " ", t).strip()


def parse(raw: str) -> Optional[dict]:
    """The spoken quiet / sleep commands, or None. Pure.
    {"intent": "quiet", "minutes": 30} | {"intent": "quiet", "until": "18:00", "loose": True} | {"intent": "quiet"}
    | {"intent": "quiet", "state": "off"} | {"intent": "sleep", "state": "on"|"off"}"""
    t = _say(raw)
    if not t or _NOT_HERALD.search(t):
        return None
    if _SLEEP_OFF.search(t):
        return {"intent": "sleep", "state": "off"}
    if _QUIET_OFF.search(t):
        return {"intent": "quiet", "state": "off"}
    if _SLEEP_ON.search(t):
        return {"intent": "sleep", "state": "on"}
    if not _QUIET_ON.search(t):
        return None
    m = _FOR.search(t)
    if m:
        if m.group("half"):
            return {"intent": "quiet", "minutes": 30}
        word = m.group("n")
        n = 1 if word in ("a", "an") else int(word) if word.isdigit() else _WORDS[word]
        minutes = n * 60 if m.group("u").startswith("h") else n
        return {"intent": "quiet", "minutes": max(1, min(720, minutes))}
    m = _UNTIL.search(t)
    if m:
        h, mi, ap = int(m.group("h")), int(m.group("m") or 0), (m.group("ap") or "").replace(" ", "")
        if mi > 59 or h > 24:
            return {"intent": "quiet"}
        loose = not ap and 1 <= h <= 12
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        return {"intent": "quiet", "until": f"{h % 24:02d}:{mi:02d}", "loose": loose}
    return {"intent": "quiet"}


def resolve_until(hhmm: str, loose: bool, now: datetime.datetime) -> float:
    """The next time it is `hhmm` (for a loose "6", the sooner of 06:00 and 18:00), as epoch s. Pure."""
    h, m = (int(x) for x in hhmm.split(":"))
    hours = {h, (h + 12) % 24} if loose and 1 <= h <= 12 else {h}
    if loose and h == 12:
        hours = {0, 12}
    best = None
    for hour in hours:
        at = now.replace(hour=hour, minute=m, second=0, microsecond=0)
        if at <= now:
            at += datetime.timedelta(days=1)
        best = at if best is None or at < best else best
    return best.timestamp()


# --- The state (pure) ---

def silent(state: dict) -> bool:
    return state.get("mode") in ("quiet", "sleep")


def start_quiet(state: dict, ts: float, minutes: Optional[int] = None, until: Optional[float] = None) -> dict:
    """"Keep quiet": an explicit time ends exactly then; none means 60 minutes, asked again at the end (4 h at most). Sleep stays sleep."""
    if state.get("mode") == "sleep":
        return state
    auto = minutes is None and until is None
    end = until if until else ts + (minutes or DEFAULT_MINUTES) * 60
    return {**state, "mode": "quiet", "started": ts, "until": end, "auto": auto, "left": False}


def start_sleep(state: dict, ts: float) -> dict:
    if state.get("mode") == "sleep":
        return state
    return {**state, "mode": "sleep", "started": ts, "until": 0.0, "auto": False, "left": False}


def end(state: dict, ts: float, by: str) -> dict:
    """Back to normal. What was held stays for the catch-up, unless you left (the return recap covers that)."""
    if not silent(state):
        return state
    held = {} if by == "left" else state.get("held") or {}
    return {**state, "mode": "normal", "until": 0.0, "auto": False, "left": False, "held": held,
            "endedAt": ts, "endedMode": state["mode"], "endedBy": by}


def step(state: dict, ts: float) -> Tuple[dict, str]:
    """Time passing. Returns (state, action): "ask" = send the silent push (already extended), "ended" = it ran out."""
    if state.get("mode") == "sleep" and ts - state.get("started", 0) >= SLEEP_MAX_S:
        return end(state, ts, "time"), "ended"
    if state.get("mode") != "quiet" or ts < state.get("until", 0):
        return state, ""
    cap = state.get("started", 0) + CAP_MINUTES * 60
    if state.get("auto") and state["until"] < cap and ts < cap:
        return {**state, "until": min(max(state["until"], ts) + 3600, cap)}, "ask"
    return end(state, ts, "time"), "ended"


def answer(state: dict, ts: float, yes: bool) -> dict:
    """The push's answer: yes keeps quiet at least another hour (still inside the cap), no ends it."""
    if state.get("mode") != "quiet":
        return state
    if not yes:
        return end(state, ts, "answer")
    cap = state.get("started", 0) + CAP_MINUTES * 60
    return {**state, "until": max(state.get("until", 0), min(ts + 3600, cap))}


def on_leave(state: dict, ts: float) -> dict:
    if state.get("mode") == "sleep":
        return end(state, ts, "left")
    return {**state, "left": True} if state.get("mode") == "quiet" else state


def on_arrival(state: dict, ts: float) -> dict:
    return end(state, ts, "arrived") if state.get("mode") == "quiet" and state.get("left") else state


def wake(state: dict, ts: float) -> dict:
    """"Good morning" or "sleep mode off"."""
    return end(state, ts, "asked") if state.get("mode") == "sleep" else state


def on_ring(state: dict, ts: float) -> dict:
    return end(state, ts, "alarm") if state.get("mode") == "sleep" else state


def last_morning(now: datetime.datetime) -> datetime.datetime:
    at = now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
    return at - datetime.timedelta(days=1) if now < at else at


def on_command(state: dict, now: datetime.datetime) -> dict:
    """Your first Talk or voice command after 05:00 ends the night's sleep."""
    if state.get("mode") == "sleep" and state.get("started", 0) < last_morning(now).timestamp():
        return end(state, now.timestamp(), "command")
    return state


def silences(state: dict, soft: bool, call: bool = False, repeat: bool = False) -> bool:
    """Is a line held by Herald's own state? Calls pass in soft, and in quiet or sleep when the same caller rings again. Pure."""
    if silent(state):
        return not (call and repeat)
    return soft and not call


# --- Catch-up ---

_GROUP = {"email": "email", "missedcall": "call", "unknowncall": "call", "unknowncallhidden": "call", "call": "call", "reminder": "reminder",
          "whatsapp": "message", "message": "message", "reaction": "message", "link": "message", "reel": "message",
          "video": "message", "location": "message", "bank": "message"}
_ORDER = (("message", "message"), ("email", "email"), ("call", "call"), ("reminder", "reminder"), ("other", "other notice"))


def hold(state: dict, kind: str, who: str = "") -> dict:
    """Count one held line: its kind and, for people, who. Never what it said."""
    group = _GROUP.get(kind, "other")
    held = {k: {"n": v["n"], "who": list(v["who"])} for k, v in (state.get("held") or {}).items()}
    entry = held.setdefault(group, {"n": 0, "who": []})
    entry["n"] += 1
    who = (who or "").strip()
    if group in ("message", "email", "call") and who and not re.match(r"^[+\d][\d\s()-]{5,}$", who) and who not in entry["who"] and len(entry["who"]) < 6:
        entry["who"].append(who)
    return {**state, "held": held}


def _names(who: List[str]) -> str:
    who = who[:3]
    return who[0] if len(who) == 1 else ", ".join(who[:-1]) + " and " + who[-1]


def catchup_line(held: dict) -> str:
    """"While I was quiet: 3 messages from Mom and Raj, 1 reminder." Pure; "" when nothing was held."""
    parts = []
    for group, noun in _ORDER:
        e = (held or {}).get(group)
        if e and e.get("n"):
            parts.append(f"{e['n']} {noun}{'' if e['n'] == 1 else 's'}" + (f" from {_names(e['who'])}" if e.get("who") else ""))
    return "While I was quiet: " + ", ".join(parts) + "." if parts else ""


def catchup_due(state: dict, ts: float, soft: bool) -> bool:
    if silent(state) or soft or not state.get("held"):
        return False
    wait = CATCHUP_AFTER_ALARM_S if state.get("endedBy") == "alarm" else CATCHUP_DELAY_S
    return ts >= state.get("endedAt", 0) + wait


def take_catchup(state: dict) -> Tuple[dict, str]:
    return {**state, "held": {}}, catchup_line(state.get("held") or {})


# --- Learned bedtime ---

def _minutes(now: datetime.datetime) -> int:
    m = now.hour * 60 + now.minute
    return m + 1440 if now.hour < 12 else m          # after midnight is the late end of the same night


def _night(now: datetime.datetime) -> datetime.date:
    return (now - datetime.timedelta(days=1)).date() if now.hour < MORNING_HOUR else now.date()


def record_bedtime(beds: List[dict], now: datetime.datetime) -> List[dict]:
    """The first sleep start of each night; the last 14 nights are kept. Pure."""
    night = _night(now).isoformat()
    if any(b.get("night") == night for b in beds):
        return beds
    return sorted(beds + [{"night": night, "min": _minutes(now)}], key=lambda b: b["night"])[-BED_KEEP:]


def _median(values: List[int]) -> int:
    v = sorted(values)
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) // 2


def median_bedtime(beds: List[dict], now: datetime.datetime) -> Optional[int]:
    """The usual bedtime for tonight's kind of night (Friday and Saturday nights are the weekend), as minutes
    from midnight (past 1440 = after midnight). None until 5 nights. Needs 3 of the same kind, else all of them."""
    if len(beds) < BED_MIN_NIGHTS:
        return None

    def weekend(b: dict) -> bool:
        return datetime.date.fromisoformat(b["night"]).weekday() in (4, 5)

    same = [b["min"] for b in beds if weekend(b) == (_night(now).weekday() in (4, 5))]
    return _median(same if len(same) >= 3 else [b["min"] for b in beds])


def soft_now(beds: List[dict], now: datetime.datetime) -> bool:
    med = median_bedtime(beds, now)
    return med is not None and med - SOFT_BEFORE_MIN <= _minutes(now) < med + SOFT_AFTER_MIN


def _hhmm(minutes: int) -> str:
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


def learned_label(beds: List[dict]) -> str:
    """"23:15 on weeknights, 00:10 on weekends", or "" before 5 nights. Pure."""
    if len(beds) < BED_MIN_NIGHTS:
        return ""
    week = [b["min"] for b in beds if datetime.date.fromisoformat(b["night"]).weekday() not in (4, 5)]
    ends = [b["min"] for b in beds if datetime.date.fromisoformat(b["night"]).weekday() in (4, 5)]
    out = []
    if len(week) >= 3:
        out.append(f"{_hhmm(_median(week))} on weeknights")
    if len(ends) >= 3:
        out.append(f"{_hhmm(_median(ends))} on weekends")
    return ", ".join(out) or f"{_hhmm(_median([b['min'] for b in beds]))} most nights"


def label(state: dict) -> str:
    if state.get("mode") == "sleep":
        return "Sleeping"
    if state.get("mode") == "quiet":
        at = datetime.datetime.fromtimestamp(state.get("until", 0))
        return f"Quiet until {at.hour % 12 or 12}:{at.minute:02d}"
    return "Normal"


# --- Storage ---

def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def _read(key: str, default: Any) -> Any:
    path = _db()
    if not os.path.exists(path):
        return default
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    finally:
        conn.close()
    try:
        return json.loads(row[0]) if row else default
    except ValueError:
        return default


def _write(key: str, value: Any) -> None:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        conn.commit()
    finally:
        conn.close()


def load() -> dict:
    saved = _read(KEY, {})
    return {**EMPTY, **{k: v for k, v in saved.items() if k in EMPTY}} if isinstance(saved, dict) else dict(EMPTY)


def load_beds() -> List[dict]:
    beds = _read(BED_KEY, [])
    return [b for b in beds if isinstance(b, dict) and "night" in b and "min" in b] if isinstance(beds, list) else []


def change(fn: Callable[..., dict], *args: Any) -> dict:
    """Read, change with a pure function, save (only if it changed). One writer at a time."""
    with _lock:
        before = load()
        after = fn(before, *args)
        if after != before:
            _write(KEY, after)
        return after


def learning() -> bool:
    try:
        import speaker
        return bool(speaker.get_settings().get("learnBedtime", True))
    except Exception:
        return True


def soft(now: datetime.datetime) -> bool:
    return learning() and soft_now(load_beds(), now)


def set_quiet(now: datetime.datetime, minutes: Optional[int] = None, until: Optional[float] = None) -> dict:
    return change(start_quiet, now.timestamp(), minutes, until)


def set_sleep(now: datetime.datetime) -> dict:
    """Sleep on; tonight's bedtime is learned from the first start of the night."""
    with _lock:
        if learning() and load().get("mode") != "sleep":
            _write(BED_KEY, record_bedtime(load_beds(), now))
    return change(start_sleep, now.timestamp())


def set_off(now: datetime.datetime, by: str = "asked") -> dict:
    return change(end, now.timestamp(), by)


def command(now: datetime.datetime) -> None:
    """Talk and voice call this on every command (cheap: it reads first)."""
    if load().get("mode") == "sleep":
        change(on_command, now)


def view(now: datetime.datetime) -> dict:
    """What the speaker card shows."""
    state, beds = load(), load_beds()
    return {"mode": state["mode"], "label": label(state), "until": int(state["until"] * 1000) if state["mode"] == "quiet" else 0,
            "soft": soft_now(beds, now) and learning() and not silent(state), "held": sum(e["n"] for e in state["held"].values()),
            "learned": learned_label(beds)}
