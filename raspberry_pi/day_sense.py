"""
day_sense.py - what are you doing right now? One state, with the reasons.

It combines the signals Sage already has (home / away, time in the room, phone
charging, your own activity, "good night", Sleep Focus, a call) into one state;
Herald holds its lines while it says asleep (speaker._quiet). Everything stays
on the Pi, nothing is sent anywhere.

States: out, settling (first minutes home), active, winding (winding down),
asleep, waking (first 20 minutes after sleep), call (overrides all but out).

decide() and score() are pure (plain numbers in, state out); DaySense below
only keeps the latest signals in memory.
"""

import threading
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

SETTLE_S = 180            # the first 3 minutes home
SETTLED_S = 45 * 60       # in the room this long counts as settled
WAKING_S = 20 * 60
NO_RESLEEP_S = 3 * 3600   # having just woken, you are not put straight back to sleep
ACTIVE_S = 5 * 60         # something you did in the last 5 minutes = awake, whatever the score
WINDING_AT = 40
ASLEEP_AT = 70
DEFAULT_WINDOW = (22 * 60, 8 * 60)   # minutes from midnight; used until your own is learned (wide, so a 3 AM night is still learned)
PRE_WINDOW_MIN = 60
CHARGING_STICKY_S = 8 * 3600   # a rise = charger in; it stays until the level drops (it sits at 100% once full)
KEEP_CHANGES = 20


class Signals(NamedTuple):
    now: float
    minute: int                      # minutes since local midnight
    home: bool
    home_since: float                # epoch s you got home (0 = unknown)
    last_activity: float             # epoch s of the last thing you did (0 = never)
    charging: bool
    asked_sleep: bool                # "good night" / sleep mode, or Sleep Focus on
    call_until: float                # epoch s a call hold runs to (0 = none)
    window: Optional[Tuple[int, int]] = None   # your learned sleep window, or None for the default


def in_window(minute: int, window: Tuple[int, int]) -> bool:
    start, end = window
    return start <= minute < end if start < end else minute >= start or minute < end


def minutes_to_window(minute: int, window: Tuple[int, int]) -> int:
    return (window[0] - minute) % 1440


def score(s: Signals) -> Tuple[int, List[str]]:
    """Sleep score 0..100 and why. Outside the night window it tops out at winding down."""
    pts, why = 0, []
    learned = s.window is not None
    window = s.window or DEFAULT_WINDOW
    inside = in_window(s.minute, window)
    pre = not inside and minutes_to_window(s.minute, window) <= PRE_WINDOW_MIN
    if inside:
        pts += 40 if learned else 20
        why.append("in your sleep window" if learned else "late at night")
    elif pre:
        pts += 20 if learned else 10
        why.append("close to your sleep window" if learned else "getting late")
    if s.home_since and s.now - s.home_since >= SETTLED_S:
        pts += 10
        why.append("settled in the room")
    if s.charging:
        pts += 15
        why.append("phone charging")
    idle = s.now - s.last_activity if s.last_activity else None
    if idle is not None:
        bonus = 30 if idle >= 3600 else 20 if idle >= 2400 else 10 if idle >= 1200 else 0
        if bonus:
            pts += bonus
            why.append(f"no activity for {int(idle // 60)} min")
    if not inside and not pre:
        pts = min(pts, ASLEEP_AT - 1)
    return min(pts, 100), why


def decide(prev: dict, s: Signals) -> Tuple[dict, List[str]]:
    """The next state from the last one and the signals. prev = {"state", "since"}. Returns (new, reasons)."""
    old, since = prev.get("state", "out"), prev.get("since", 0.0)
    if not s.home:
        return {"state": "out", "since": since if old == "out" else s.now}, ["phone away"]
    if s.call_until > s.now:
        return {"state": "call", "since": since if old == "call" else s.now}, ["on a call"]
    if s.home_since and s.now - s.home_since < SETTLE_S:
        return {"state": "settling", "since": since if old == "settling" else s.now}, ["just got home"]
    awake_now = s.last_activity and s.now - s.last_activity < ACTIVE_S
    if old == "asleep":
        if awake_now and s.last_activity > since and not s.asked_sleep:
            return {"state": "waking", "since": s.now, "woke": s.now}, ["you did something"]
        return {"state": "asleep", "since": since}, ["still asleep"]
    if old == "waking" and s.now - since < WAKING_S and not s.asked_sleep:
        return {"state": "waking", "since": since, "woke": prev.get("woke", since)}, ["just woke up"]
    if s.asked_sleep:
        return {"state": "asleep", "since": since if old == "asleep" else s.now}, ["you said good night"]
    if awake_now:
        return {"state": "active", "since": since if old == "active" else s.now}, ["you did something just now"]
    pts, why = score(s)
    woke = prev.get("woke", 0.0)
    if s.now - woke < NO_RESLEEP_S:
        pts = min(pts, ASLEEP_AT - 1)
    state = "asleep" if pts >= ASLEEP_AT else "winding" if pts >= WINDING_AT else "active"
    return {"state": state, "since": since if old == state else s.now, "woke": woke}, [f"score {pts}"] + why


class DaySense:
    """Keeps the latest signals in memory and the last few state changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.home = False
        self.home_since = 0.0
        self.last_activity = 0.0
        self.call_until = 0.0
        self.sleep_focus = False          # Sleep Focus on, from an iPhone Shortcut
        self._battery: Optional[Tuple[float, int]] = None
        self._charging_until = 0.0
        self._state = {"state": "out", "since": 0.0}
        self._reasons: List[str] = []
        self.changes: List[dict] = []

    # --- Signals in (any thread) ---

    def activity(self, now: Optional[float] = None) -> None:
        with self._lock:
            self.last_activity = now or time.time()

    def arrived(self, now: Optional[float] = None) -> None:
        with self._lock:
            self.home, self.home_since = True, now or time.time()

    def sync_home(self, home: bool) -> None:
        """Where the phone link says you are, for after Sage restarts while you are home (arrival time unknown)."""
        with self._lock:
            if home and not self.home:
                self.home, self.home_since = True, 0.0
            elif not home and self.home:
                self.home, self.home_since = False, 0.0

    def left(self) -> None:
        with self._lock:
            self.home, self.home_since = False, 0.0

    def focus(self, on: bool) -> None:
        with self._lock:
            self.sleep_focus = bool(on)

    def call(self, until: float) -> None:
        with self._lock:
            self.call_until = until

    def battery(self, level: int, now: Optional[float] = None) -> None:
        """A battery read: a rise means the charger is in; it stays "charging" until the level drops."""
        now = now or time.time()
        with self._lock:
            if self._battery is not None:
                prev_at, prev = self._battery
                if level > prev:
                    self._charging_until = now + CHARGING_STICKY_S
                elif level < prev:
                    self._charging_until = 0.0
            self._battery = (now, level)

    # --- State out ---

    def evaluate(self, minute: int, now: Optional[float] = None, asked_sleep: bool = False,
                 window: Optional[Tuple[int, int]] = None) -> dict:
        now = now or time.time()
        with self._lock:
            sig = Signals(now, minute, self.home, self.home_since, self.last_activity, now < self._charging_until,
                          asked_sleep or self.sleep_focus, self.call_until, window)
            new, why = decide(self._state, sig)
            if new["state"] != self._state["state"]:
                self.changes.append({"at": int(now * 1000), "from": self._state["state"], "to": new["state"], "why": why})
                del self.changes[:-KEEP_CHANGES]
            self._state, self._reasons = new, why
            return self._view()

    def _view(self) -> dict:
        return {"state": self._state["state"], "since": int(self._state["since"] * 1000), "why": list(self._reasons),
                "changes": list(self.changes[-5:])}

    def view(self) -> dict:
        with self._lock:
            return self._view()


day_sense = DaySense()
