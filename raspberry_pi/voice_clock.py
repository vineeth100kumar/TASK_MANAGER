"""Alarm, timer and ringing commands from words, for the Siri shortcut.

A Python port of the web app's quick rules (src/services/voiceCommands.ts parseVoice), which only run in
a page. Returns an intent voice_assistant already knows (alarm_set, alarm_cancel/off/on, timer_start,
timer_add, timer, ring, alarm_list) or None. Keep it in step with the TypeScript.
"""
import datetime
import re
from typing import Any, Dict, List, Optional

_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
         "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90}
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _number_words(s: str) -> str:
    words, out, i = s.split(), [], 0
    while i < len(words):
        w, nxt = words[i], _ONES.get(words[i + 1]) if i + 1 < len(words) else None
        v = _ONES.get(w)
        if v is not None and v >= 20 and v % 10 == 0 and nxt is not None and 1 <= nxt <= 9:
            out.append(str(v + nxt)); i += 2
            continue
        out.append(str(v) if v is not None else w)
        i += 1
    return " ".join(out)


def _clean(raw: str) -> str:
    t = f" {raw.lower()} "
    t = re.sub(r"[,!?]", " ", t)
    t = re.sub(r"\ba\.m\.?", "am", t)
    t = re.sub(r"\bp\.m\.?", "pm", t)
    t = re.sub(r"\bo'?clock\b", " ", t)
    t = re.sub(r"\b(\d{1,2})\s*(am|pm)\b", r"\1 \2", t)
    t = re.sub(r"\s+", " ", t)
    return f" {_number_words(t.strip())} "


def _hhmm(h: int, m: int) -> str:
    return f"{h:02d}:{m:02d}"


def _next_occurrence(h: int, m: int, now: datetime.datetime) -> int:
    if h > 12 or h == 0:
        return h % 24
    cur = now.hour * 60 + now.minute
    cands = [h % 12, h % 12 + 12]
    ahead = [((c * 60 + m - cur) + 1440) % 1440 or 1440 for c in cands]
    return cands[0 if ahead[0] <= ahead[1] else 1]


def _fix(h: int, m: int, t: str, now: datetime.datetime) -> str:
    if h > 12:
        return _hhmm(h % 24, m)
    if re.search(r"\b(morning|am)\b", t):
        return _hhmm(h % 12, m)
    if re.search(r"\b(afternoon|evening|tonight|night|pm)\b", t):
        return _hhmm(h % 12 + 12, m)
    if re.search(r"\b(wake me|tomorrow)\b", t):
        return _hhmm(12 if h == 12 else h % 12, m)
    return _hhmm(_next_occurrence(h, m, now), m)


def parse_clock(t: str, now: datetime.datetime) -> Optional[str]:
    rel = re.search(r"\bin (\d+|an|a) ?(hour|hr|minute|min)s?(?: and (?:a )?(half|\d+ ?(?:minute|min)s?))?", t)
    if rel:
        n = 1 if rel[1] in ("a", "an") else int(rel[1])
        mins = n * 60 if rel[2].startswith("h") else n
        if rel[3]:
            mins += 30 if rel[3] == "half" else int(re.match(r"\d+", rel[3])[0])
        d = now + datetime.timedelta(minutes=mins)
        return _hhmm(d.hour, d.minute)
    if re.search(r"\bnoon\b|\bmidday\b", t):
        return "12:00"
    if re.search(r"\bmidnight\b", t):
        return "00:00"
    m = re.search(r"\bhalf past (\d{1,2})\b", t)
    if m:
        return _fix(int(m[1]), 30, t, now)
    m = re.search(r"\bquarter (past|to) (\d{1,2})\b", t)
    if m:
        return _fix(int(m[2]), 15, t, now) if m[1] == "past" else _fix((int(m[2]) + 11) % 12 or 12, 45, t, now)
    for hit in re.finditer(r"\b(\d{1,2})(?:[: .](\d{2}))? ?(am|pm)?\b", t):
        after = t[hit.end():].lstrip()
        if re.match(r"(min|hour|hr|sec|day|week|time|alarm)", after) and not hit[3] and not hit[2]:
            continue
        if hit[2] is None and hit[3] is None and not re.search(r"\b(at|for|to|wake me up|alarm)\s*$", t[:hit.start()]):
            continue
        h, mi = int(hit[1]), int(hit[2]) if hit[2] else 0
        if h > 24 or mi > 59:
            continue
        if hit[3]:
            return _hhmm(h % 12 + (12 if hit[3] == "pm" else 0), mi)
        return _fix(h, mi, t, now)
    return None


def parse_days(t: str) -> List[int]:
    if re.search(r"\bevery ?day\b|\bdaily\b|\beach day\b", t):
        return list(range(7))
    if re.search(r"\bweekdays?\b|\bwork ?days?\b|\bmonday (?:to|through|till) friday\b", t):
        return [0, 1, 2, 3, 4]
    if re.search(r"\bweekends?\b", t):
        return [5, 6]
    if not re.search(r"\b(every|each|on|and)\b", t):
        return []
    return [i for i, d in enumerate(_DAYS) if re.search(rf"\b{d}s?\b|\b{d[:3]}\b", t)]


def parse_duration(t: str) -> Optional[int]:
    if re.search(r"\bhalf an? hour\b", t):
        return 1800
    if re.search(r"\bquarter of an hour\b", t):
        return 900
    total, found = 0.0, False
    for m in re.finditer(r"(\d+(?:\.\d+)?|an?|half) ?(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b(?: and a half)?", t):
        qty = 1 if m[1] in ("a", "an") else 0.5 if m[1] == "half" else float(m[1])
        secs = {"h": 3600, "m": 60}.get(m[2][0], 1)
        total += qty * secs + (secs / 2 if "and a half" in m[0] else 0)
        found = True
    if not found:
        bare = re.search(r"\b(?:for|of) (\d+)\b", t)          # "timer for 10" means minutes
        return int(bare[1]) * 60 if bare else None
    return round(total)


def parse(raw: str, now: datetime.datetime) -> Optional[Dict[str, Any]]:
    t = _clean(raw)
    has = lambda p: re.search(p, t) is not None
    if has(r"^ (?:please )?snooze(?: (?:the|my|that|it))?(?: alarm| ringing)?(?: for \d+ minutes?)? $"):
        return {"intent": "ring", "action": "snooze"}
    if has(r"^ (?:please )?(?:stop|dismiss|silence|quiet|shut up|turn off|switch off)(?: (?:the|my|that|it))?(?: alarm| ringing| ring| noise| beeping| beep)? $"):
        return {"intent": "ring", "action": "stop"}
    if has(r"\b(?:stop|dismiss|silence|snooze)\b.*\balarm\b|\balarm\b.*\b(?:stop|dismiss|silence|snooze)\b") and not has(r"\b(?:cancel|delete|remove|set|turn off all)\b"):
        return {"intent": "ring", "action": "snooze" if has("snooze") else "stop"}
    secs = parse_duration(t)
    if has(r"\btimers?\b") or (has(r"\b(start|set)\b") and secs and not has(r"\balarm|wake\b")):
        if has(r"\b(cancel|delete|remove|clear|stop|reset|end|kill)\b"):
            return {"intent": "timer", "action": "cancel"}
        if has(r"\bpause\b|\bhold\b"):
            return {"intent": "timer", "action": "pause"}
        if has(r"\b(resume|continue|restart|carry on|unpause)\b"):
            return {"intent": "timer", "action": "resume"}
        if has(r"\badd\b|\bextend\b|\bmore\b|\bextra\b") and secs:
            return {"intent": "timer_add", "seconds": secs}
        return {"intent": "timer_start", "seconds": secs} if secs else None
    if has(r"\balarms?\b") and has(r"^ (?:what|which|any|do i have|how many|show|list|tell|read|check)\b") \
            and not has(r"^ set\b|\b(?:cancel|delete|remove|turn|switch|disable|enable|stop|snooze)\b"):
        return {"intent": "alarm_list"}
    if has(r"\b(alarms?|wake me)\b"):
        every = has(r"\b(all|every|my) alarms\b") and not has(r"\bevery (day|weekday)\b")
        time = parse_clock(t, now)
        if has(r"\b(cancel|delete|remove|clear|get rid of)\b"):
            return {"intent": "alarm_cancel", "time": time, "all": every}
        if has(r"\b(turn off|switch off|disable|stop|pause|skip)\b"):
            return {"intent": "alarm_off", "time": time, "all": every}
        if has(r"\b(turn on|switch on|enable|resume)\b"):
            return {"intent": "alarm_on", "time": time, "all": every}
        if time:
            lab = re.search(r"\b(?:called|named|labell?ed|label)\s+(.+?)(?:\s+(?:at|for|every|on)\b.*)?$", raw, re.I)
            return {"intent": "alarm_set", "time": time, "days": parse_days(t), "label": (lab[1].strip() if lab else "")[:40]}
    return None
