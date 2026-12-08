"""brain_digest.py - the brain's nightly digest: a few short facts about yesterday go into memory.

At 03:00 local (Sage time zone) run() sends the counts of yesterday (tasks done, tasks overdue, habits done
and missed, a few titles) to the "digest" job; its facts are saved with memory.remember. Hidden items are
never counted by title or listed. The model may only use the given data (check); without it, or if it
fails, one plain fact made from the counts is saved. Does nothing unless SAGE_BRAIN is on.
"""

from __future__ import annotations

import asyncio
import datetime
import re
from typing import Optional

import brain
import item_shape
import notifier
import system_health

DIGEST_TIME = "03:00"
CHECK_EVERY_SECONDS = 300
META_KEY = "brainDigestDate"
MAX_NAMES = 5
MAX_FACT = 100

# {"facts": ["<1-100 characters, no quote, backslash or control character>", ... up to 3]}
GRAMMAR = r'''root ::= "{\"facts\": [" fact ("," " "? fact){0,2} "]}"
fact ::= "\"" char{1,100} "\""
char ::= [^"\\\x00-\x1f]
'''


def _day(today) -> datetime.date:
    return today if isinstance(today, datetime.date) else datetime.date.fromisoformat(str(today)[:10])


def gather(today) -> dict:
    """Counts for one day from the Sage database, plus up to 5 overdue titles and 5 missed habit names.
    Hidden items are left out of everything, counts included."""
    day = _day(today)
    iso = day.isoformat()
    tz = notifier._tz(notifier.get_prefs())

    def local_day(value: str) -> str:
        when = notifier.parse_when(value, tz)
        return when.astimezone(tz).date().isoformat() if when else str(value or "")[:10]

    done = [i for i in notifier.completed_since((day - datetime.timedelta(days=1)).isoformat()) if local_day(i.get("completedAt")) == iso]
    overdue = [i for i in notifier.open_items()
               if not item_shape.is_hidden(i) and not item_shape.is_alarm(i)
               and str(i.get("dueDate") or "")[:10] and str(i.get("dueDate"))[:10] < iso]
    habits_done, missed = 0, []
    noon = datetime.datetime.combine(day, datetime.time(12, 0))
    for h in notifier.habits():
        if item_shape.is_hidden(h) or str(h.get("createdAt") or "")[:10] > iso:
            continue
        if iso in (h.get("history") or []):
            habits_done += 1
        elif notifier.habit_due(h, noon):
            missed.append(str(h.get("name") or "").strip())
    return {
        "date": iso,
        "done": len(done),
        "overdue": len(overdue),
        "habitsDone": habits_done,
        "habitsMissed": len(missed),
        "overdueTitles": [_clean(i.get("title")) for i in overdue[:MAX_NAMES] if _clean(i.get("title"))],
        "missedHabits": [_clean(n) for n in missed[:MAX_NAMES] if _clean(n)],
    }


def _clean(s: object, n: int = 60) -> str:
    return re.sub(r"[\x00-\x1f\"\\{}]", " ", str(s or "")).strip()[:n]


def _active(facts: dict) -> bool:
    return any(facts.get(k) for k in ("done", "overdue", "habitsDone", "habitsMissed"))


def prompt(facts: dict, context: str = "") -> str:
    lines = [f"Tasks completed: {facts.get('done', 0)}", f"Tasks overdue: {facts.get('overdue', 0)}",
             f"Habits done: {facts.get('habitsDone', 0)}", f"Habits missed: {facts.get('habitsMissed', 0)}"]
    if facts.get("overdueTitles"):
        lines.append("Overdue tasks: " + "; ".join(facts["overdueTitles"]))
    if facts.get("missedHabits"):
        lines.append("Missed habits: " + "; ".join(facts["missedHabits"]))
    ctx = _clean(context, 300)
    return ("Here is how the user's day went.\n" + "\n".join(lines) + "\n"
            + (f"What you know about the user: {ctx}\n" if ctx else "")
            + "Write up to 3 short factual notes (under 100 characters each) about how the user's day went "
              "that would help an assistant later. Only use the data given. Reply as JSON: {\"facts\": [\"...\"]}")


def _names(facts: dict) -> list:
    return [n for n in (facts.get("overdueTitles") or []) + (facts.get("missedHabits") or []) if str(n).strip()]


def check(facts: dict, out: dict) -> tuple:
    items = out.get("facts")
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        return False, "count"
    counts = {str(facts.get(k)) for k in ("done", "overdue", "habitsDone", "habitsMissed") if facts.get(k) is not None}
    names = sorted({str(n).strip() for n in _names(facts)}, key=len, reverse=True)
    for fact in items:
        if not isinstance(fact, str) or not 1 <= len(fact.strip()) <= MAX_FACT:
            return False, "length"
        if re.search(r"[\"\\\x00-\x1f]", fact):
            return False, "chars"
        rest, named = fact, False
        for n in names:
            if n.lower() in rest.lower():
                named = True
                rest = re.sub(re.escape(n), " ", rest, flags=re.I)
        numbers = re.findall(r"\d+", rest)
        if not named and not numbers:
            return False, "ungrounded"
        if any(n not in counts for n in numbers):
            return False, "invented_number"
        # A capital letter inside a sentence is a name: only the given titles may supply one.
        for m in re.finditer(r"\b[A-Z][a-z]+", rest):
            before = rest[:m.start()].rstrip()
            if before and before[-1] not in ".!?:;" and m.group(0).lower() not in _CALENDAR:
                return False, "invented_name"
    return True, ""


_CALENDAR = {d.lower() for d in ("Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March "
                                  "April May June July August September October November December").split()}


def _stamp(facts: dict, text: str) -> str:
    """Memory dates a fact by the day it was saved; name the day it describes."""
    try:
        return f"{datetime.date.fromisoformat(str(facts.get('date'))).strftime('%a %d %b')}: {text}"
    except ValueError:
        return text


def apply(facts: dict, out: dict) -> None:
    import memory
    for fact in out["facts"][:3]:
        memory.remember(_stamp(facts, fact))


def fallback(facts: dict) -> None:
    """One plain fact made from the counts, only if the day had any activity."""
    if not _active(facts):
        return
    import memory
    parts = []
    if facts.get("done"):
        parts.append(f"Done {facts['done']} task{'s' if facts['done'] != 1 else ''}")
    if facts.get("overdue"):
        parts.append(f"{facts['overdue']} overdue")
    if facts.get("habitsDone"):
        parts.append(f"{facts['habitsDone']} habit{'s' if facts['habitsDone'] != 1 else ''} done")
    if facts.get("missedHabits"):
        parts.append("missed habit: " + ", ".join(facts["missedHabits"][:3]))
    elif facts.get("habitsMissed"):
        parts.append(f"missed {facts['habitsMissed']} habit{'s' if facts['habitsMissed'] != 1 else ''}")
    text = ", ".join(parts)
    memory.remember(_stamp(facts, text[:1].upper() + text[1:]))


brain.JOBS["digest"] = brain.Job(prompt=prompt, grammar=GRAMMAR, keys=("facts",), n_predict=120, timeout_s=60.0,
                                 check=check, apply=apply, fallback=fallback)


# --- Schedule: once a day at DIGEST_TIME, Sage time zone ---

def _last() -> Optional[str]:
    conn = notifier._connect()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (META_KEY,)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _mark(day: str) -> None:
    conn = notifier._connect()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (META_KEY, day))
        conn.commit()
    finally:
        conn.close()


def due(now_local: datetime.datetime, last: Optional[str]) -> bool:
    hour, minute = (int(x) for x in DIGEST_TIME.split(":"))
    if now_local < now_local.replace(hour=hour, minute=minute, second=0, microsecond=0):
        return False
    return last != now_local.date().isoformat()


def tick(now_local: datetime.datetime) -> bool:
    """One scheduler pass: if due and the brain is on, queue yesterday's digest once. True if queued."""
    if not brain.enabled() or not due(now_local, _last()):
        return False
    facts = gather(now_local.date() - datetime.timedelta(days=1))
    _mark(now_local.date().isoformat())
    if not _active(facts):
        return False
    brain.submit(brain.JOBS["digest"], facts)
    return True


async def run(local_now) -> None:
    """local_now() returns the current time in the user's time zone."""
    await asyncio.sleep(120)
    while True:
        system_health.beat(CHECK_EVERY_SECONDS)
        try:
            await asyncio.to_thread(tick, local_now())
        except Exception as e:
            print(f"brain: digest failed {e}", flush=True)
        await asyncio.sleep(CHECK_EVERY_SECONDS)
