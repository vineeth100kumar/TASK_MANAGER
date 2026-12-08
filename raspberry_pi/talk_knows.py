"""Sage Talk "knows you": the user's name, day answers, and "remember that ...".

Everything here is templates on the Pi. The user's tasks and memory never leave it (no Groq).
SAGE_TALK_CHAT=0 turns it off (talk_api skips these calls).
"""
import datetime
import re
from typing import List, Optional

import memory

_CALL = re.compile(r"\bcall(?:\s+(?:the\s+user|me|him|her|them))?\s+[\"']?([A-Za-z][\w'-]*)", re.I)
_REMEMBER = re.compile(r"^(?:please\s+)?(?:remember\s+that\s+|note\s+that\s+|remember\s+(?=(?:i|i'm|i've|i'll|i'd|my)\b))(.{3,})$", re.I)   # not "remember to ..." (a reminder)
_KNOW = re.compile(r"^(?:what|tell me what)\s+(?:do|did)\s+you\s+(?:know|remember)\s+about\s+me\b|^what\s+have\s+you\s+(?:learned|remembered)\s+about\s+me\b", re.I)
_DAY = re.compile(r"^(?:how(?:'s|\s+is)\s+my\s+day|what(?:'s|\s+is)\s+my\s+day\s+like)(?:\s+today)?$", re.I)     # not "how's my day tomorrow"
_NEXT = re.compile(r"^what(?:'s|\s+is)\s+(?:next|coming\s+up)(?:\s+today|\s+for\s+me)?$", re.I)   # not "what's next week"
_FREE = re.compile(r"^am\s+i\s+free\s+(.+)$", re.I)
_SLOTS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (18, 22), "tonight": (18, 24)}
REFUSED = "I can't keep phone numbers, emails or links."
GOT_IT = "Got it, I'll remember that."


def address() -> str:
    """The name from USER.md ("Call the user Vineeth."), "sir" if it says so, else ""."""
    m = _CALL.search(memory.user() or "")
    name = m.group(1) if m else ""
    return "sir" if name.lower() == "sir" else name


def _say(body: str) -> str:
    """Put the name in front ("Vineeth, you have ...") or just start the sentence with a capital."""
    a = address()
    return f"{a[:1].upper()}{a[1:]}, {body}" if a else body[:1].upper() + body[1:]


def _t(hhmm: str) -> str:
    import voice_command as vc
    return vc._spoken_time(hhmm)


def _hour(token: str) -> Optional[int]:
    """Minutes after midnight for "5", "5:30 pm", "17:45", "noon"; None if there's no time."""
    m = re.search(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm|a\.m\.|p\.m\.)?", token, re.I)
    if not m:
        return 720 if "noon" in token.lower() else None
    h, mm, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()[:1]
    if h > 23 or mm > 59:
        return None
    if ap == "p" and h < 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 6:
        h += 12                       # "free at 5" means 5 PM
    return h * 60 + mm


def _open(items: list, date: str) -> list:
    sel = [i for i in items if str(i.get("dueDate") or "") == date]
    return sorted(sel, key=lambda i: str(i.get("dueTime") or "99:99"))


def _next_line(items: list, now: datetime.datetime) -> str:
    today = now.date().isoformat()
    hhmm = now.strftime("%H:%M")
    day = _open(items, today)
    timed = [i for i in day if i.get("dueTime") and str(i["dueTime"]) >= hhmm]
    if timed:
        return f"next is {timed[0].get('title') or 'Untitled'} at {_t(timed[0]['dueTime'])}."
    untimed = [i for i in day if not i.get("dueTime")]
    if untimed:
        return f"next is {untimed[0].get('title') or 'Untitled'}."
    later = sorted([i for i in items if str(i.get("dueDate") or "") > today],
                   key=lambda i: (str(i["dueDate"]), str(i.get("dueTime") or "99:99")))
    if later:
        import voice_command as vc
        i = later[0]
        at = f" at {_t(i['dueTime'])}" if i.get("dueTime") else ""
        return f"next is {i.get('title') or 'Untitled'} {vc._say_date(i['dueDate'], now.date())}{at}."
    return "you're all clear."


def _free(rest: str, items: list, now: datetime.datetime) -> Optional[str]:
    rest = rest.strip().rstrip("?.! ").lower()
    tomorrow = "tomorrow" in rest
    if re.search(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\bnext\b|\bweek|\bmonth|\bweekend\b", rest):
        return None                   # only today and tomorrow are answered here
    date = (now.date() + datetime.timedelta(days=1 if tomorrow else 0)).isoformat()
    timed = [i for i in _open(items, date) if i.get("dueTime")]
    title = lambda i: i.get("title") or "Untitled"      # noqa: E731
    slot = next((s for s in _SLOTS if s in rest), None)
    if slot:
        lo, hi = _SLOTS[slot]
        busy = [i for i in timed if lo <= int(str(i["dueTime"])[:2]) < hi]
        when = ("tomorrow " if tomorrow else "") + slot if (tomorrow or slot == "tonight") else "this " + slot
        if not busy:
            return _say(f"you're free {when}.")
        return _say(f"you have {', '.join(title(i) for i in busy[:3])} {when}.")
    h = _hour(rest)
    if h is None:
        if not tomorrow:
            return None
        if not timed:
            return _say("you're free tomorrow.")
        return _say(f"you have {len(timed)} timed thing{'s' if len(timed) != 1 else ''} tomorrow, first {title(timed[0])} at {_t(timed[0]['dueTime'])}.")
    busy = [i for i in timed if h <= int(str(i["dueTime"])[:2]) * 60 + int(str(i["dueTime"])[3:5]) < h + 60]
    at = "at " + _t(f"{h // 60:02d}:{h % 60:02d}")
    if not busy:
        return _say(f"you're free {'tomorrow ' if tomorrow else ''}{at}.")
    return _say(f"{at}{' tomorrow' if tomorrow else ''} you have {title(busy[0])}.")


def day_answer(text: str, now: datetime.datetime, items: list) -> Optional[str]:
    """A spoken line for the day questions, from open non-hidden items; None if it isn't one."""
    t = " ".join(text.lower().replace("\u2019", "'").split()).strip("?.! ")
    t = re.sub(r"^(?:hey\s+)?(?:sage[\s,]+)?", "", t)
    if not (_DAY.match(t) or _NEXT.match(t) or _FREE.match(t)):
        return None
    if callable(items):
        items = items()
    if _DAY.match(t):
        day = _open(items, now.date().isoformat())
        if not day:
            return _say("nothing is on for today.")
        return _say(f"you have {len(day)} thing{'s' if len(day) != 1 else ''} today.") + " " + _sentence(_next_line(items, now))
    if _NEXT.match(t):
        return _say(_next_line(items, now))
    m = _FREE.match(t)
    return _free(m.group(1), items, now) if m else None


def _sentence(s: str) -> str:
    return s[:1].upper() + s[1:]


def remember_fact(text: str) -> Optional[str]:
    """The fact in "remember that ...", "remember I ...", "note that I ...", else None."""
    t = " ".join(text.replace("’", "'").split())
    m = _REMEMBER.match(t)
    return m.group(1).strip().rstrip(".!") if m else None


def is_know(text: str) -> bool:
    return bool(_KNOW.match(" ".join(text.lower().split()).strip("?.! ")))


def know_line() -> str:
    facts: List[str] = [f["text"] for f in memory.all()][-3:][::-1]
    if not facts:
        return "I don't know anything about you yet."
    return "I know: " + "; ".join(facts) + "."
