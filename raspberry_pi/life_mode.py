"""
life_mode.py - Work mode and Chill mode.

Work mode shows everything. Chill mode shows only personal items; work items
stay saved and one tap away, they are just out of sight, and their reminders
wait until you are back in Work mode.

The mode follows the phone link (phone_link.py) when Auto is on: the phone at
home means Chill, away means Work. Choosing a mode by hand lasts until the
next time you arrive or leave, then Auto takes over again. With Auto off, the
mode you pick stays until you pick the other one.

Without a phone link (no Bluetooth, or the phone hasn't been seen since the
Pi started) Auto stays on Work, so nothing is hidden because of a guess.

Arriving: when the phone comes back after being away for AWAY_MINUTES, the
Pi records an arrival ("lifeModeArrival") and sets Chill once. The first time
Sage is opened after that, the web app says "Welcome home" and marks the
arrival welcomed, so it shows once per arrival. Switching to Work afterwards
sticks until the next arrival or departure.

Settings live in the metadata table under "lifeMode". Reminders held back in
Chill live under "lifeModeHeld" and go out as one push when Work mode returns.
"""

import asyncio
import json
import os
import sqlite3
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
import system_health

DB_PATH = os.getenv("SAGE_DB_PATH", "sage_sync.db")
MODES = ("work", "chill")
HELD_KEEP = 50
REJOIN_MIN_S = float(os.getenv("SAGE_REJOIN_MIN_SECONDS", "10"))   # any return after this long gets a spoken welcome back
AWAY_MINUTES = int(os.getenv("SAGE_ARRIVAL_AWAY_MINUTES", "15"))
LEAVE_HOLD_S = float(os.getenv("SAGE_LEAVE_HOLD_SECONDS", "180"))   # a Bluetooth drop shorter than this is a flap, not you leaving
EARLY_GOODBYE_S = float(os.getenv("SAGE_EARLY_GOODBYE_SECONDS", "15"))   # ...but the goodbye itself is said this soon after the phone is gone, not after the full hold

DEFAULTS: Dict[str, Any] = {
    "auto": True,          # follow home/away
    "mode": "work",        # the mode when Auto is off
    "override": None,      # {"mode": ..., "home": bool}: a hand-picked mode until home/away changes
    "urgentThrough": False,  # in Chill, still send reminders for urgent or overdue work
}

# Set by db_server: returns (known, home). known is False when there is no
# phone link or the phone hasn't been seen since the Pi started.
# Set by db_server: when the phone was last seen (epoch s), 0 if never.
last_seen: Callable[[], float] = lambda: 0.0

presence: Callable[[], Tuple[bool, bool]] = lambda: (False, False)

# Set by db_server: called (from a worker thread) once per arrival, e.g. the soundbar greeting.
on_arrival: Optional[Callable[[float], None]] = None
# Called (from a worker thread) when the phone leaves, e.g. the soundbar goodbye.
on_leave: Optional[Callable[[], None]] = None
on_leaving: Optional[Callable[[], None]] = None         # the phone has been gone EARLY_GOODBYE_S: say the goodbye now, the trip is only counted after the full hold
on_flap_back: Optional[Callable[[], None]] = None       # ...and the phone came back inside the hold: it was a flap, the next real leave gets its goodbye
on_return: Optional[Callable[[float], None]] = None     # the phone is back, however short the trip (the presence journal)


# --- Storage ---

def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
    return conn


def _read(key: str, default: Any) -> Any:
    conn = _connect()
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def _write(key: str, value: Any) -> None:
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        conn.commit()
    finally:
        conn.close()


def get_settings() -> dict:
    saved = _read("lifeMode", {})
    out = dict(DEFAULTS)
    if isinstance(saved, dict):
        out.update({k: v for k, v in saved.items() if k in DEFAULTS})
    if out["mode"] not in MODES:
        out["mode"] = "work"
    ov = out.get("override")
    if not (isinstance(ov, dict) and ov.get("mode") in MODES):
        out["override"] = None
    return out


def _save_settings(settings: dict) -> None:
    _write("lifeMode", {k: settings.get(k, v) for k, v in DEFAULTS.items()})


# --- Deciding the mode ---

def resolve(settings: dict, known: bool, home: bool) -> Tuple[dict, dict]:
    """The mode right now, and the settings to keep (a hand-picked mode is
    dropped once you arrive or leave). Pure, so it is easy to test."""
    settings = dict(settings)
    at_home = bool(known and home)
    if not settings["auto"]:
        mode, source = settings["mode"], "manual"
    else:
        ov = settings.get("override")
        if ov and bool(ov.get("home")) == at_home:
            mode, source = ov["mode"], "override"
        else:
            settings["override"] = None
            mode = "chill" if at_home else "work"
            source = "presence" if known else "no-phone"
    state = {
        "mode": mode,
        "source": source,
        "auto": settings["auto"],
        "known": bool(known),
        "home": at_home,
        "urgentThrough": settings["urgentThrough"],
    }
    return state, settings


def choose(settings: dict, mode: str, known: bool, home: bool) -> dict:
    """Settings after picking a mode by hand."""
    if mode not in MODES:
        raise ValueError("mode must be work or chill")
    settings = dict(settings)
    if settings["auto"]:
        at_home = bool(known and home)
        auto_mode = "chill" if at_home else "work"
        # Picking what Auto would pick anyway just clears the override.
        settings["override"] = None if mode == auto_mode else {"mode": mode, "home": at_home}
    else:
        settings["mode"] = mode
    return settings


_watch: Optional["ArrivalWatch"] = None    # the running watch, so a short Bluetooth drop doesn't flip the mode either


def held_presence() -> tuple:
    """presence(), but still home while a drop is inside the leave hold. Work/Chill uses this,
    so a Bluetooth flap neither switches the mode nor clears a mode picked by hand."""
    known, home = presence()
    if not home and _watch is not None and _watch.gone_at is not None:
        return known, True
    return known, home


def current() -> dict:
    known, home = held_presence()
    settings = get_settings()
    state, kept = resolve(settings, known, home)
    if kept != settings:
        _save_settings(kept)
    return state


def set_mode(mode: str) -> dict:
    known, home = held_presence()
    _save_settings(choose(get_settings(), mode, known, home))
    return current()


def update_settings(update: dict) -> dict:
    settings = get_settings()
    if "auto" in update:
        auto = bool(update["auto"])
        if auto != settings["auto"]:
            # Turning Auto off keeps whatever mode is showing now.
            if not auto:
                settings["mode"] = current()["mode"]
            settings["auto"] = auto
            settings["override"] = None
    if "urgentThrough" in update:
        settings["urgentThrough"] = bool(update["urgentThrough"])
    if "mode" in update:
        known, home = held_presence()
        settings = choose(settings, update["mode"], known, home)
    _save_settings(settings)
    return current()


# --- Which items Chill hides ---

def is_personal(item: dict) -> bool:
    # Same rule as the web app (src/utils/taskLists.ts contextOf).
    return str(item.get("lifeContext") or "").lower() in ("personal", "life")


def is_alarm(item: dict) -> bool:
    return "alarm" in (item.get("labels") or [])


def hidden_in_chill(item: dict) -> bool:
    """Work items are out of sight in Chill. LUMO alarms always ring."""
    return not is_personal(item) and not is_alarm(item)


def lets_through(item: dict, today: str) -> bool:
    """With urgentThrough on: urgent or overdue work still reminds in Chill."""
    due = (item.get("dueDate") or "")[:10]
    return item.get("priority") == "urgent" or bool(due and due < today)


# --- Reminders held back in Chill ---

def held() -> List[dict]:
    value = _read("lifeModeHeld", [])
    return value if isinstance(value, list) else []


def hold(item: dict) -> None:
    entries = [h for h in held() if h.get("id") != item.get("id")]
    entries.append({"id": item.get("id"), "title": item.get("title") or "Untitled", "heldAt": int(time.time())})
    _write("lifeModeHeld", entries[-HELD_KEEP:])


def clear_held() -> None:
    _write("lifeModeHeld", [])


# --- Arrival: Welcome home ---

def arrival() -> Optional[dict]:
    value = _read("lifeModeArrival", None)
    return value if isinstance(value, dict) and value.get("id") else None


def pending_welcome() -> Optional[dict]:
    a = arrival()
    return a if a and not a.get("welcomed") else None


def mark_welcomed(arrival_id: Optional[int] = None) -> None:
    a = arrival()
    if a and (arrival_id is None or a["id"] == arrival_id):
        a["welcomed"] = True
        _write("lifeModeArrival", a)


def record_arrival(now: Optional[float] = None) -> dict:
    """You just got home: remember it for one Welcome home, and set Chill
    (clearing any hand-picked mode; a later pick of Work still sticks)."""
    now = time.time() if now is None else now
    entry = {"id": int(now * 1000), "at": int(now), "welcomed": False}
    _write("lifeModeArrival", entry)
    settings = get_settings()
    settings["override"] = None
    if not settings["auto"]:
        settings["mode"] = "chill"
    _save_settings(settings)
    return entry


class ArrivalWatch:
    """Notices the phone coming back after at least `away_minutes` out."""

    def __init__(self, away_minutes: float = AWAY_MINUTES, leave_hold_s: float = 0.0, early_hold_s: float = 0.0):
        self.away_minutes = away_minutes
        self.early_hold_s = early_hold_s   # inside the hold, this long gone = "leaving" (the goodbye), once per absence
        self.leaving = False               # True for the reading where that happens
        self.flap_back = False             # True for the reading where the phone is back inside the hold after a goodbye was said
        self._early_done = False
        self.leave_hold_s = leave_hold_s   # the phone must stay gone this long before it counts as left
        self.gone_at: Optional[float] = None    # when the phone was first lost, while we wait out the hold
        self.gone_seen = 0.0
        self.left_at: Optional[float] = None
        self.was_home: Optional[bool] = None
        self.away_s = 0.0       # how long the last absence lasted (set on arrival)
        self.just_left = False  # True for the reading where the phone left
        self.rejoined = False   # True when the phone is back after at least REJOIN_MIN_S (any trip)
        self.returned = False   # True for the reading where the phone is back, however short the trip

    def update(self, known: bool, home: bool, now: float, last_seen: float = 0.0) -> bool:
        """True exactly when this reading is an arrival."""
        at_home = bool(known and home)
        arrived = False
        self.just_left = False
        self.leaving = False
        self.flap_back = False
        self.rejoined = False
        self.returned = False
        if at_home:
            self.flap_back = self.gone_at is not None and self._early_done
            self.gone_at = None
            self._early_done = False
        if self.was_home is not None:
            if self.was_home and not at_home:
                if self.gone_at is None:
                    self.gone_at, self.gone_seen = now, last_seen or now
                if now - self.gone_at < self.leave_hold_s:
                    if self.early_hold_s and not self._early_done and now - self.gone_at >= self.early_hold_s:
                        self._early_done = self.leaving = True
                    return False        # maybe a flap: keep counting as home until the hold is up
                self.left_at = self.gone_seen
                self.just_left = True
                self.gone_at = None
            elif at_home and not self.was_home and self.left_at is not None:
                self.away_s = now - self.left_at
                arrived = self.away_s >= self.away_minutes * 60
                self.rejoined = self.away_s >= REJOIN_MIN_S
                self.returned = True
                self.left_at = None
        self.was_home = at_home
        return arrived


# --- Live updates ---

Broadcast = Callable[[dict], Awaitable[None]]


async def run(broadcast: Broadcast, every: float = 3.0) -> None:
    """Tells the web app whenever the mode changes (arriving, leaving, or a
    pick on another device)."""
    last: Optional[dict] = None
    global _watch
    watch = _watch = ArrivalWatch(leave_hold_s=LEAVE_HOLD_S, early_hold_s=EARLY_GOODBYE_S)
    while True:
        system_health.beat(max(every, 1))
        try:
            known, home = presence()
            arrived = watch.update(known, home, time.time(), last_seen())
            if watch.leaving and on_leaving:
                try:
                    await asyncio.to_thread(on_leaving)
                except Exception as e:
                    print(f"Leaving hook failed: {e}")
            if watch.flap_back and on_flap_back:
                try:
                    await asyncio.to_thread(on_flap_back)
                except Exception as e:
                    print(f"Flap-back hook failed: {e}")
            if watch.just_left and on_leave:
                try:
                    await asyncio.to_thread(on_leave)
                except Exception as e:
                    print(f"Leave hook failed: {e}")
            if watch.returned and on_return:
                try:
                    await asyncio.to_thread(on_return, watch.away_s)
                except Exception as e:
                    print(f"Return hook failed: {e}")
            if arrived:
                await asyncio.to_thread(record_arrival)
            if (arrived or watch.rejoined) and on_arrival:
                try:
                    await asyncio.to_thread(on_arrival, watch.away_s)
                except Exception as e:
                    print(f"Arrival hook failed: {e}")
            state = await asyncio.to_thread(current)
            state = {**state, "welcome": await asyncio.to_thread(pending_welcome)}
            if state != last:
                last = state
                await broadcast({"type": "LIFE_MODE", **state})
        except Exception as e:
            print(f"Life mode check failed: {e}")
        await asyncio.sleep(every)
