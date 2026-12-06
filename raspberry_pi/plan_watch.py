"""
plan_watch.py - Herald spots a plan in a message ("come at 5pm?") and offers a reminder.

The notification preview is the only text Sage sees (no WhatsApp read API), so this
catches a plan about half the time. It never makes anything on its own: a draft waits
in Sage until you add it or dismiss it.

Privacy: names, numbers, amounts, emails and links are blanked out on the Pi BEFORE
anything is sent to the AI ("{person} says: come at 5pm"). The AI answers in a fixed
format using only those blanks, and the real values are put back here. Everything
except load/save and the AI call is pure.
"""

import datetime
import hashlib
import json
import os
import re
import sqlite3
import time
from typing import Callable, Dict, List, Optional, Tuple

KEY = "planDrafts"
KEEP_S = 3 * 86400
MAX_DRAFTS = 50

# Time words, day words and invitation verbs: a cheap local check before anything else.
_TIME_RE = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b|\b([01]?\d|2[0-3]):([0-5]\d)\b", re.I)
_DAY_RE = re.compile(r"\b(today|tonight|tomorrow|tmrw|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|morning|evening)\b", re.I)
_INVITE_RE = re.compile(r"\b(come|coming|meet|join|free|lunch|dinner|breakfast|movie|party|trip|let'?s|lets|wanna|want to|plan|reach|pick|catch up|hang out|go out|come out)\b", re.I)

# What is blanked, in this order. Times like "5pm" are never blanked: the AI needs them.
_BLANKS: List[Tuple[str, "re.Pattern"]] = [
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("link", re.compile(r"https?://\S+|www\.\S+", re.I)),
    ("amount", re.compile(r"(?:₹|rs\.?|inr)\s*[\d,]+(?:\.\d+)?|[\d,]+(?:\.\d+)?\s*(?:rs\b\.?|rupees|inr|₹)", re.I)),
    ("number", re.compile(r"\+?\d[\d\s\-()]{8,}\d")),
    ("account", re.compile(r"(?:\bxx|\*{2,})\d{3,}|\b\d{6,}\b", re.I)),
]
_LEFTOVER_RE = re.compile(r"\d{4,}")   # a long digit run left after blanking: not sure it is safe to send


def looks_like_plan(text: str) -> bool:
    """A time, or a day plus an invitation word. Local and cheap. Pure."""
    text = text or ""
    if _TIME_RE.search(text):
        return True
    return bool(_DAY_RE.search(text) and _INVITE_RE.search(text))


def blank(sender: str, text: str, known_names: Optional[List[str]] = None) -> Tuple[str, Dict[str, str]]:
    """The message with every identifier replaced by a {blank}, and what each blank stood for.
    Emails, links and numbers go first, then names of people Sage knows become {person2}, {person3}... Pure."""
    mapping: Dict[str, str] = {"{person}": sender}
    counts: Dict[str, int] = {"person": 1}
    out = text or ""
    for name, pattern in _BLANKS:
        def swap(m, name=name):
            counts[name] = counts.get(name, 0) + 1
            token = "{%s}" % name if counts[name] == 1 else "{%s%d}" % (name, counts[name])
            mapping[token] = m.group(0)
            return token
        out = pattern.sub(swap, out)
    for name in sorted({n.strip() for n in (known_names or []) + [sender] if n and len(n.strip()) >= 3}, key=len, reverse=True):
        def swap_name(m):
            if m.group(0).lower() == sender.lower():
                return "{person}"
            counts["person"] += 1
            token = "{person%d}" % counts["person"]
            mapping[token] = m.group(0)
            return token
        out = re.sub(r"(?<![\w{])" + re.escape(name) + r"(?!\w)", swap_name, out, flags=re.I)
    return out, mapping


def fill(text: str, mapping: Dict[str, str]) -> Optional[str]:
    """Put the real values back. None if the AI used a blank it was never given. Pure."""
    for token in re.findall(r"\{\w+\}", text):
        if token not in mapping:
            return None
    for token, value in mapping.items():
        text = text.replace(token, value)
    return text


PLAN_SYSTEM = """You help a personal task app notice plans in chat messages. The message has its names, \
numbers, amounts and links replaced by blanks such as {person} or {amount}. Use ONLY the blanks you are \
given, exactly as written, and never invent a name, number or amount.

Decide if the message proposes or confirms a plan the reader may want a reminder for (meeting, going out, \
a time to be somewhere). Reply in EXACTLY this format, five lines, nothing else:
PLAN: yes or no
TITLE: a short title for the reminder, at most 8 words
DATE: today, tomorrow, a weekday name, or empty if none is given
TIME: 24-hour HH:MM, or empty if none is given
SAY: one plain sentence, at most 18 words, telling the reader about it and asking if they want a reminder
If PLAN is no, leave the other four lines empty after their labels."""

_FIELD_RE = re.compile(r"^\s*(PLAN|TITLE|DATE|TIME|SAY)\s*:\s*(.*)$", re.I | re.M)
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def resolve_date(word: str, today: datetime.date) -> str:
    """today / tomorrow / a weekday name / an ISO date, as an ISO date; "" if it can't be told. Pure."""
    word = (word or "").strip().lower()
    if word in ("today", "tonight"):
        return today.isoformat()
    if word in ("tomorrow", "tmrw"):
        return (today + datetime.timedelta(days=1)).isoformat()
    if word in _WEEKDAYS:
        ahead = (_WEEKDAYS.index(word) - today.weekday()) % 7
        return (today + datetime.timedelta(days=ahead)).isoformat()
    try:
        return datetime.date.fromisoformat(word).isoformat()
    except ValueError:
        return ""


def parse_reply(reply: str, mapping: Dict[str, str], today: datetime.date) -> Optional[dict]:
    """The AI's five lines as a draft, blanks filled back in. None for "no plan" or anything off-format. Pure."""
    fields = {k.upper(): v.strip() for k, v in _FIELD_RE.findall(reply or "")}
    if fields.get("PLAN", "").lower() != "yes":
        return None
    title = fill(fields.get("TITLE", "")[:120], mapping)
    say = fill(fields.get("SAY", "")[:240], mapping)
    if not title or not say:
        return None
    time_of_day = fields.get("TIME", "")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time_of_day):
        time_of_day = ""
    return {"title": title[:80], "date": resolve_date(fields.get("DATE", ""), today), "time": time_of_day, "say": say}


def local_time(text: str) -> str:
    """The first time of day in the text as HH:MM, or "". Pure."""
    m = _TIME_RE.search(text or "")
    if not m:
        return ""
    if m.group(3):
        hour, minute, ap = int(m.group(1)) % 12, int(m.group(2) or 0), m.group(3).lower()
        if hour == 0 and ap == "am" and int(m.group(1)) != 12:
            return ""
        return f"{hour + (12 if ap == 'pm' else 0):02d}:{minute:02d}"
    return f"{int(m.group(4)):02d}:{m.group(5)}"


def local_draft(sender: str, text: str, today: datetime.date) -> dict:
    """What can be said without the AI: the sender and whatever time or day the text names. Pure."""
    day = _DAY_RE.search(text or "")
    at = local_time(text)
    when = " at " + at if at else ""
    return {"title": f"Plan with {sender}", "date": resolve_date(day.group(1), today) if day else "", "time": at,
            "say": f"{sender} mentioned a plan{when}. Want a reminder?"}


def make_draft(sender: str, text: str, today: datetime.date, ask: Optional[Callable[[str, str], str]],
               known_names: Optional[List[str]] = None) -> Optional[dict]:
    """A draft for this message, or None. `ask(system, user)` is the AI; it only ever sees the blanked text.
    If it is missing, fails or answers off-format, or the blanking looks incomplete, the local draft stands in."""
    if not looks_like_plan(text):
        return None
    blanked, mapping = blank(sender, text, known_names)
    if ask is not None and not _LEFTOVER_RE.search(blanked):
        try:
            reply = ask(PLAN_SYSTEM, f"Message: {{person}} says: {blanked}")
        except Exception:
            reply = ""
        if reply:
            fields = {k.upper(): v.strip() for k, v in _FIELD_RE.findall(reply)}
            if fields.get("PLAN", "").lower() == "no":
                return None
            draft = parse_reply(reply, mapping, today)
            if draft:
                return draft
    return local_draft(sender, text, today)


# --- The waiting drafts (a short list kept in the metadata table) ---

def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def load() -> List[dict]:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (KEY,)).fetchone()
    finally:
        conn.close()
    try:
        drafts = json.loads(row[0]) if row else []
    except ValueError:
        drafts = []
    return drafts if isinstance(drafts, list) else []


def save(drafts: List[dict]) -> None:
    conn = sqlite3.connect(_db())
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (KEY, json.dumps(drafts)))
        conn.commit()
    finally:
        conn.close()


def add(drafts: List[dict], sender: str, text: str, draft: dict, now: float) -> Tuple[List[dict], Optional[dict]]:
    """Add a draft unless the same message is already waiting. Returns (drafts, the new one or None). Pure."""
    ident = hashlib.sha1(f"{sender}|{text}".encode("utf-8")).hexdigest()[:12]
    live = [d for d in drafts if now - d.get("at", 0) < KEEP_S]
    if any(d["id"] == ident for d in live):
        return live, None
    entry = {**draft, "id": ident, "sender": sender, "at": now, "status": "new"}
    return ([entry] + live)[:MAX_DRAFTS], entry


def waiting(drafts: List[dict], now: float) -> List[dict]:
    return [d for d in drafts if d.get("status") == "new" and now - d.get("at", 0) < KEEP_S]


def set_status(drafts: List[dict], draft_id: str, status: str) -> Optional[dict]:
    """Mark a draft added or dismissed. Returns it, or None if there is no such waiting draft. Pure."""
    for d in drafts:
        if d["id"] == draft_id and d.get("status") == "new":
            d["status"] = status
            return d
    return None


def item_payload(draft: dict, today: str, now_iso: str) -> dict:
    """The to-do made when you add a draft, in the shape the web app expects. Pure."""
    payload = {
        "id": f"plan-{now_iso[:19].replace('-', '').replace(':', '').replace('T', '')}-{os.urandom(3).hex()}",
        "title": draft["title"],
        "entityType": "task",
        "status": "todo",
        "priority": "medium",
        "labels": ["plan"],
        "isInbox": False,
        "isFocus": False,
        "dueDate": draft.get("date") or today,
        "source": "plan",
    }
    if draft.get("time"):
        payload["dueTime"] = draft["time"]
    return payload
