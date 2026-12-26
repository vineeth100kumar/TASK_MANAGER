"""today.py - the Today list as the clock's Tasks screen shows it."""

import datetime
from typing import List, Tuple
from zoneinfo import ZoneInfo

import item_shape
import notifier
from desk.alarms import is_alarm
from desk.controller import fit

MAX_ITEMS = 5
# The firmware keeps 96 bytes per line, less the terminating 0.
LINE_LEN = 95


def _plan(items: List[dict], now: datetime.datetime, tz: ZoneInfo):
    """(due today, overdue) without alarms (they have their own place) and
    hidden tasks (they stay off the clock)."""
    return notifier.plan_for_today([i for i in items if not is_alarm(i) and not item_shape.is_hidden(i)], now, tz)


def rows(items: List[dict], now: datetime.datetime, tz: ZoneInfo) -> List[Tuple[str, str, str]]:
    """(item id, title, line) for what's due today in Today's order, then
    what's overdue, the line as "07:30 Gym" or "Pay rent (overdue)"."""
    due, overdue = _plan(items, now, tz)
    out = []
    for item in due:
        at = notifier._time_of_day(item, tz)
        title = item.get("title") or "Untitled"
        out.append((item.get("id", ""), title, fit(f"{at} {title}" if at else title, LINE_LEN)))
    for item in overdue:
        title = item.get("title") or "Untitled"
        out.append((item.get("id", ""), title, fit(f"{title} (overdue)", LINE_LEN)))
    return out


def lines(items: List[dict], now: datetime.datetime, tz: ZoneInfo) -> List[str]:
    return [line for _, _, line in rows(items, now, tz)][:MAX_ITEMS]


def timed(items: List[dict], now: datetime.datetime, tz: ZoneInfo) -> List[Tuple[datetime.datetime, str]]:
    """Today's events and tasks that have a time, as (when, title), soonest first."""
    out = []
    for item in _plan(items, now, tz)[0]:
        at = notifier._time_of_day(item, tz)
        if at:
            h, m = (int(x) for x in at.split(":"))
            out.append((now.replace(hour=h, minute=m, second=0, microsecond=0), item.get("title") or "Untitled"))
    return sorted(out, key=lambda e: e[0])
