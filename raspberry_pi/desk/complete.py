"""
complete.py - ticking an item from the clock, the way the web app does it.

The web app's transitionStatus (src/services/api.ts) does more than set
"done": every dose is ticked, and a repeating item gets its next copy. The
Pi's item_actions.mark_done does only the first part, so the rest is here.
The rules are src/utils/recurrence.ts and reminders.ts in Python.
"""

import calendar
import datetime
import re
import uuid
from typing import List, Optional, Tuple

import notifier

_OLD_RULES = {"daily": ("every", 1, "days"), "every day": ("every", 1, "days"), "weekly": ("every", 1, "weeks"),
              "every week": ("every", 1, "weeks"), "biweekly": ("every", 2, "weeks"), "monthly": ("every", 1, "months"),
              "every month": ("every", 1, "months"), "yearly": ("every", 12, "months"),
              "annually": ("every", 12, "months"), "every year": ("every", 12, "months")}


def _add_months(d: datetime.date, n: int, day: int) -> datetime.date:
    year, month = divmod(d.year * 12 + d.month - 1 + n, 12)
    return datetime.date(year, month + 1, min(day, calendar.monthrange(year, month + 1)[1]))


def next_occurrence(rule: Optional[str], due: Optional[str], today: datetime.date) -> Optional[datetime.date]:
    """The day the next copy is due, or None for a rule that isn't understood."""
    r = (rule or "").lower().strip()
    weekdays = None
    if r in ("weekdays", "every weekday"):
        parsed = ("every", 1, "days")
        weekdays = [1, 2, 3, 4, 5]
    elif r == "monthly:last":
        parsed = ("every", 1, "months")
    elif r in _OLD_RULES:
        parsed = _OLD_RULES[r]
    elif m := re.match(r"^weekly:([0-6](?:,[0-6])*)$", r):
        parsed = ("every", 1, "days")
        weekdays = [int(x) for x in m.group(1).split(",")]   # 0 is Sunday
    elif m := re.match(r"^(every|after):(\d+):(days|weeks|months)$", r):
        parsed = (m.group(1), max(1, int(m.group(2))), m.group(3))
    elif m := re.match(r"^every\s+(\d+)\s+(day|week|month)s?$", r):
        parsed = ("every", max(1, int(m.group(1))), m.group(2) + "s")
    else:
        return None
    kind, n, unit = parsed
    base = today if kind == "after" else datetime.date.fromisoformat(due[:10]) if due else today

    def step(d: datetime.date) -> datetime.date:
        if unit == "months":
            return _add_months(d, n, 31 if r == "monthly:last" else base.day)
        d += datetime.timedelta(days=n * (7 if unit == "weeks" else 1))
        while weekdays and d.isoweekday() % 7 not in weekdays:
            d += datetime.timedelta(days=1)
        return d

    nxt = step(base)
    while kind != "after" and nxt <= today:   # a late daily task comes back once, not seven times
        nxt = step(nxt)
    return nxt


def _shift(value: Optional[str], days: int) -> Optional[str]:
    """"YYYY-MM-DD" or "YYYY-MM-DDTHH:mm" moved by whole days, keeping the time."""
    if not value:
        return None
    moved = (datetime.date.fromisoformat(value[:10]) + datetime.timedelta(days=days)).isoformat()
    return moved + value[10:]


def next_copy(item: dict, today: datetime.date) -> Optional[dict]:
    """The next copy of a repeating item (api.ts createNextOccurrence)."""
    anchor = item.get("dueDate") or item.get("startDate") or str(item.get("startAt") or "")[:10] or None
    due = next_occurrence(item.get("repeatRule"), anchor, today)
    if due is None:
        return None
    delta = (due - (datetime.date.fromisoformat(anchor[:10]) if anchor else today)).days
    lead = item.get("reminderLeadMinutes")
    copy = {**item, "id": str(uuid.uuid4()), "status": "todo", "completedAt": None, "actual": None, "version": 1,
            "startDate": _shift(item.get("startDate"), delta),
            "dueDate": _shift(item.get("dueDate"), delta) if item.get("dueDate") else (None if item.get("startAt") else due.isoformat()),
            "startAt": _shift(item.get("startAt"), delta), "endAt": _shift(item.get("endAt"), delta),
            "remindAt": _shift(item.get("remindAt"), delta) if lead is None else None,
            "isInbox": False, "isFocus": False, "focusOrder": None, "snoozedUntil": None, "snoozeCount": 0,
            "waitingFor": None, "blockedReason": None, "spawnedNextId": None, "dosesDone": [],
            "spawnedFromId": item.get("id")}
    for name in ("key", "createdAt", "updatedAt", "lastTouchedAt"):
        copy.pop(name, None)
    if lead is not None:   # a lead-time reminder ("30 min before") follows the new date
        if copy.get("entityType") == "event":
            at = (copy["startAt"] or "")[:16]
        else:
            day = copy["dueDate"] or copy["startDate"]
            at = f"{day[:10]}T{copy.get('dueTime') or '09:00'}" if day else ""
        if at:
            copy["remindAt"] = (datetime.datetime.fromisoformat(at) - datetime.timedelta(minutes=lead)).strftime("%Y-%m-%dT%H:%M")
    return copy


def tick(actions, item: dict, source: str, today: datetime.date) -> List[Tuple[dict, int]]:
    """Finish `item` through item_actions (run it off the event loop). Returns
    each (item, revision) saved, to be announced; [] when the item is gone."""
    done = actions.mark_done(item["id"], source)
    if not done:
        return []
    saved = [done]
    fields = {}
    doses = notifier.dose_times(item)
    if doses:
        fields["dosesDone"] = doses
    if item.get("repeatRule") and not item.get("spawnedNextId"):
        copy = next_copy(item, today)
        if copy:
            saved.append(actions.create_item(copy, source, "desk-repeat"))
            fields["spawnedNextId"] = copy["id"]
    if fields:
        saved.append(actions.set_fields(item["id"], fields, source))
    return [s for s in saved if s]
