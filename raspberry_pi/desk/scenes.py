"""
scenes.py - what firmware 2.25 added, as part of the Desk (desk.py).

Ticking tasks and focus sessions from the Tasks screen, the countdown to the
next event, rain ahead, what you missed while out, nobody home, Sage's words
while it speaks and the sunrise before an alarm. Nothing here is sent to older
firmware, which gets exactly what it got before.
"""

import asyncio
import datetime
import logging
import re
import time
from collections import deque
from typing import Optional

import item_actions
import item_shape
import notification_seen
import notifier
from desk import ambient, complete, missed, settings as desk_settings, today
from desk.gallery import MEMORY_DAYS
from desk.controller import fit

log = logging.getLogger("desk")

SCENES_FIRMWARE = (2, 25)
# Buttons' actions that only firmware 2.25 knows.
SCENE_ACTIONS = ("task_prev", "task_next", "task_done", "focus_start", "focus_toggle")
INFO_SCREENS = ("MISSED", "RAIN")
SOURCE = "desk"
SELECT_SECONDS = 60          # a chosen row is let go after this long untouched
TICK_SECONDS = 1.5           # how long the tick shows before the new list
TICK_GAP = 5                 # at most one tick light for things done elsewhere in this long
FRESH_SECONDS = 180          # finished longer ago than this is old news (a sync catching up)
BURST = 3                    # more than this finished at once is a bulk sync
MISSED_WAIT = 30             # seconds home for the phone to hand over what arrived while out
MISSED_KEEP = 30 * 60
MISSED_READ_SECONDS = 30     # the missed list has the screen this long before music may take it
RAIN_SHOWS = 30              # seconds the rain screen stays up
SUBTITLE_LEN = 110
WET = ("rain", "storm", "snow")


class Scenes:
    """Mixed into Desk, which has link, now, settings, controller and so on."""

    def _init_scenes(self, completed) -> None:
        self.completed = completed
        self.tick_delay = TICK_SECONDS
        self.missed_wait = MISSED_WAIT
        self.rain_shows = RAIN_SHOWS
        # The Tasks screen: (id, title, line) for all of today's, and the choice.
        self.rows: list = []
        self.sel_id: Optional[str] = None
        self.sel_at = 0.0
        self.done_count = self.total_count = 0
        self.sent_tasks = {"cmd": "SHOW_TASKS", "items": []}
        self.seen_done: Optional[set] = None
        self.ticked_at = -float(TICK_GAP)
        self.holding_tasks = False
        self.timed: list = []
        self.sent_next: Optional[dict] = None
        self.rain_hours: list = []
        self.rain: Optional[dict] = None        # the RAIN command in force
        self.rain_end: Optional[datetime.datetime] = None   # the end of the spell already dealt with
        self.sent_weather: Optional[dict] = None
        self.missed: list = []
        self.missed_until = 0.0                 # older notifications are taken until this
        self.missed_expires = 0.0
        self.missed_due = False                 # to be shown once it can be
        self.seen_live: deque = deque(maxlen=200)   # fingerprints of notifications that came while home
        self.missed_shown_at = 0.0
        self.back_screen = ""                   # where MISSED or RAIN was opened from
        self.sent_away = False
        self.speaking = False
        self.voice_line = ""
        self.sunrise: Optional[tuple] = None    # (alarm key, minutes) the clock is rising for
        self.sunrise_at: Optional[datetime.datetime] = None

    @property
    def has_scenes(self) -> bool:
        return self.firmware_at_least(SCENES_FIRMWARE)

    def scene_on(self, name: str) -> bool:
        return self.has_scenes and self.settings["lights"]["scenes"][name]

    def card_up(self) -> bool:
        card = self.controller.card
        return bool(card) and self.controller._clock() < card.expires_at

    def busy(self) -> bool:
        """Something that shouldn't be talked over: an alarm, a card or a call."""
        return bool(self.alarms.ringing) or self.card_up()

    async def scene_tick(self) -> None:
        """Once a second."""
        if not self.link.connected or not self.has_scenes:
            return
        if self.sel_id is not None and self.mono() - self.sel_at >= SELECT_SECONDS:
            await self.select(None)
        await self.send_next()
        await self.sunrise_tick()
        await self.rain_tick()
        await self.missed_tick()

    async def scenes_redraw(self) -> None:
        """What a freshly connected 2.25 clock needs, beyond the rest."""
        if not self.has_scenes:
            return
        await self.send_away(force=True)
        await self.send_next(force=True)
        await self.link.send({**self.rain, "alert": False} if self.rain else {"cmd": "RAIN", "on": False})
        await self.link.send({"cmd": "MISSED", "list": missed.summary(self.missed) if self.controller.screen == "MISSED" else []})
        await self.link.send(self.voice_command())
        self.sunrise = None
        if not await self.sunrise_tick():
            await self.link.send({"cmd": "SUNRISE", "left_s": 0, "total_s": 0})

    # --- Tasks ---

    def sel_row(self) -> int:
        """The chosen row on the clock's list, -1 for none."""
        return next((i for i, r in enumerate(self.rows[:today.MAX_ITEMS]) if r[0] == self.sel_id), -1)

    def tasks_command(self) -> dict:
        command = {"cmd": "SHOW_TASKS", "items": self.today}
        if self.has_scenes:
            command.update(done=self.done_count, total=self.total_count, sel=self.sel_row())
        return command

    async def send_tasks(self, force: bool = False) -> None:
        command = self.tasks_command()
        if not self.holding_tasks and (force or command != self.sent_tasks):
            self.sent_tasks = command
            await self.link.send(command)

    def done_today(self) -> list:
        """Items finished today, local time (never hidden ones or alarms)."""
        now = self.now()
        try:
            items = self.completed((now.date() - datetime.timedelta(days=1)).isoformat())
        except Exception as e:
            log.warning("Couldn't read what was finished: %s", e)
            return []
        out = []
        for item in items:
            when = notifier.parse_when(item.get("completedAt"), now.tzinfo)
            if when and when.astimezone(now.tzinfo).date() == now.date() and not item_shape.is_hidden(item):
                out.append(item)
        return out

    def recent_done(self) -> list:
        """The gallery's memories: what was finished in the last week."""
        since = self.now().date() - datetime.timedelta(days=MEMORY_DAYS)
        return self.completed(since.isoformat())

    async def update_tally(self, rows: list) -> None:
        """Count today's tasks, and light a tick for one finished elsewhere."""
        shown = [r[0] for r in self.rows[:today.MAX_ITEMS]]
        self.rows = rows
        if self.sel_row() < 0:
            self.sel_id = None
        if not self.has_scenes:
            return
        seen = self.seen_done
        done = await self.recount()
        new = [] if seen is None else [i for i in done if i.get("id") not in seen]
        now = self.now()
        fresh = [i for i in new if (now - notifier.parse_when(i["completedAt"], now.tzinfo)).total_seconds() < FRESH_SECONDS]
        if (not fresh or len(new) > BURST or self.holding_tasks or self.phone_away
                or self.mono() - self.ticked_at < TICK_GAP):
            return
        item_id = fresh[-1].get("id")
        await self.show_tick(shown.index(item_id) if item_id in shown else -1)

    async def recount(self) -> list:
        """Today's tally afresh. Returns what's been finished today."""
        done = await asyncio.to_thread(self.done_today)
        self.done_count, self.total_count = len(done), len(done) + len(self.rows)
        self.seen_done = {i.get("id") for i in done}
        return done

    async def show_tick(self, row: int) -> None:
        """TASK_DONE now, the new list once the tick has been seen."""
        self.ticked_at = self.mono()
        self.holding_tasks = True
        await self.link.send({"cmd": "TASK_DONE", "i": row, "done": self.done_count, "total": self.total_count})
        self._spawn(self._guard(self.list_after_tick()))

    async def list_after_tick(self) -> None:
        await asyncio.sleep(self.tick_delay)
        self.holding_tasks = False
        await self.send_tasks(force=True)

    async def select(self, row: Optional[int]) -> None:
        self.sel_id = None if row is None else self.rows[row][0]
        self.sel_at = self.mono()
        await self.link.send({"cmd": "TASK_SEL", "i": -1 if row is None else row})

    async def task_action(self, action: str) -> None:
        """LEFT, RIGHT and OK on the Tasks screen."""
        count = min(len(self.rows), today.MAX_ITEMS)
        if self.controller.screen != "TASKS" or self.holding_tasks or not count:
            return
        row = self.sel_row()
        if action == "task_done" and row >= 0:
            await self.tick_task(self.sel_id)
        elif action == "task_done" or row < 0:
            await self.select(count - 1 if action == "task_prev" else 0)
        else:
            await self.select((row + (1 if action == "task_next" else -1)) % count)

    async def tick_task(self, item_id: str) -> None:
        """Mark a task done from the clock, and show it."""
        item = next((i for i in await asyncio.to_thread(self.items) if i.get("id") == item_id), None)
        if item is None:
            return   # finished or deleted meanwhile
        row = next((i for i, r in enumerate(self.rows[:today.MAX_ITEMS]) if r[0] == item_id), -1)
        self.holding_tasks = True
        saved = []
        try:
            saved = await asyncio.to_thread(complete.tick, self.actions, item, SOURCE, self.now().date())
        finally:
            if not saved:
                self.holding_tasks = False
        if not saved:
            return
        self.sel_id = None
        if self.seen_done is not None:
            self.seen_done.add(item_id)
        self.done_count += 1
        await self.show_tick(row)
        for changed, rev in saved:
            await self.broadcast(item_actions.change_event(rev, changed["id"], SOURCE))
        await self.refresh()

    # --- The song's position ---

    def song_progress(self, media: dict, track: tuple) -> dict:
        """How far into the song and how long it is, as SPOTIFY takes them.
        Zeros when the phone hasn't said (and for older clocks, as before)."""
        progress = duration = 0.0
        if self.has_scenes and track[0]:
            duration = media.get("duration") or 0
            elapsed, heard = media.get("elapsed"), media.get("elapsedAt") or 0
            # A position reported before this song started belongs to the last one.
            if elapsed is not None and heard >= (self.track_started if track == self.track else time.time()) - 2:
                moving = (time.time() - heard) * (media.get("rate") or 0) if media.get("playing") else 0
                progress = min(elapsed + moving, duration or elapsed + moving)
        return {"progress_ms": int(progress * 1000), "duration_ms": int(duration * 1000)}

    # --- Focus sessions ---

    async def focus_start(self) -> None:
        row = next((r for r in self.rows if r[0] == self.sel_id), None) if self.controller.screen == "TASKS" else None
        focus = self.settings["focus"]
        await self.run_focus(focus["minutes"], fit(row[1], 95) if row else "", row[0] if row else "", 1, focus["sessions"])

    async def run_focus(self, minutes: int, task: str, task_id: str, session: int, sessions: int, is_break: bool = False) -> None:
        self.timer.start_focus(minutes, task, task_id, session, sessions, is_break)
        await self.link.send(self.timer.command())
        if self.controller.screen != "TIMER" and not self.controller.card:
            await self.controller.show_screen("TIMER")
        await self.announce()

    async def focus_toggle(self) -> None:
        if self.timer.focus and self.timer.state in ("running", "paused"):
            await self.timer_do("toggle")
        else:
            await self.focus_start()

    async def focus_done_button(self, button: str) -> None:
        """A press on a finished focus session or break."""
        timer = self.timer
        task, task_id, session, sessions = timer.task, timer.task_id, timer.session, timer.sessions
        focus = self.settings["focus"]
        if not timer.is_break and button == "RIGHT":
            await self.run_focus(focus["breakMinutes"], task, task_id, session, sessions, is_break=True)
        elif timer.is_break and button == "OK" and session < sessions:
            await self.run_focus(focus["minutes"], task, task_id, session + 1, sessions)
        else:
            tick = not timer.is_break and button == "OK" and task_id
            await self.timer_do("cancel")
            if tick:
                await self.tick_task(task_id)

    # --- The next event ---

    async def send_next(self, force: bool = False) -> None:
        if not self.has_scenes:
            return
        now = self.now()
        command = {"cmd": "NEXT"}
        ahead = next((e for e in self.timed if e[0] > now), None) if self.scene_on("next") else None
        if ahead:
            command.update(title=fit(ahead[1], 31), h=ahead[0].hour, m=ahead[0].minute,
                           in_s=int((ahead[0] - now).total_seconds()))
        same = self.sent_next is not None and {**command, "in_s": 0} == {**self.sent_next, "in_s": 0}
        if force or not same:
            if await self.link.send(command):
                self.sent_next = command

    # --- Rain ---

    def weather_command(self) -> dict:
        """The last weather as this clock takes it."""
        keys = ("cmd", "temp_c", "icon") + (("hi", "lo", "sunrise", "sunset") if self.has_scenes else ())
        return {k: v for k, v in self.weather.items() if k in keys}

    def night_window(self) -> bool:
        """Asleep, or inside the night hours, whether or not night mode is switched on."""
        now = self.now()
        return self.asleep or desk_settings.in_night({"night": {**self.settings["night"], "enabled": True}}, now.hour, now.minute)

    async def rain_off(self) -> None:
        if self.rain:
            self.rain = None
            await self.link.send({"cmd": "RAIN", "on": False})

    async def rain_tick(self) -> None:
        """Warn once per spell of rain ahead, and end the warning when it's past."""
        if not self.has_scenes:
            return
        now = self.now()
        spell = ambient.rain_spell(self.rain_hours, now) if self.scene_on("rain") else None
        hour = datetime.timedelta(hours=1)
        known = spell is not None and self.rain_end is not None and spell[0] <= self.rain_end + hour
        if self.rain and not (known and now < self.rain_end + hour):
            await self.rain_off()
        if spell is None:
            return
        start, end = spell
        if known:
            self.rain_end = max(self.rain_end, end)
            if self.rain:
                command = self.rain_command(start, end)
                if {**command, "alert": True} != self.rain:
                    self.rain = command
                    await self.link.send({**command, "alert": False})
            return
        if (self.weather or {}).get("icon") in WET:
            if start <= now:
                self.rain_end = end   # already raining: nothing to warn of
            return
        if self.night_window() or self.phone_away or self.busy() or not self.link.connected:
            return   # said later, if it's still ahead
        self.rain, self.rain_end = self.rain_command(start, end), end
        await self.link.send(self.rain)
        await self.show_info("RAIN")
        self._spawn(self._guard(self.rain_screen_leaves()))

    def rain_command(self, start: datetime.datetime, end: datetime.datetime) -> dict:
        hour24 = self.settings["clock"]["hour24"]
        when = f"{start.hour}:00" if hour24 else f"{start.hour % 12 or 12} {'PM' if start.hour >= 12 else 'AM'}"
        event = next((title for at, title in self.timed if at >= self.now() and start <= at < end), None)
        h0, pct = ambient.rain_bars(self.rain_hours, self.now())
        note = f"Take an umbrella to {event}" if event else "Take an umbrella if you go out"
        return {"cmd": "RAIN", "on": True, "title": fit(f"Rain from about {when}", 31), "note": fit(note, 47),
                "h0": h0, "pct": pct, "alert": True}

    async def rain_screen_leaves(self) -> None:
        await asyncio.sleep(self.rain_shows)
        if self.controller.screen == "RAIN":
            await self.close_info()

    async def show_info(self, screen: str) -> None:
        if self.controller.screen not in INFO_SCREENS:
            self.back_screen = self.controller.screen
        await self.controller.show_screen(screen)

    async def close_info(self) -> None:
        if self.controller.screen == "MISSED":
            await self.clear_missed()
        await self.controller.show_screen(self.back_screen or self.settings["homeScreen"])

    # --- Missed while out ---

    def phone_note(self, note: dict) -> None:
        """One of the phone's notifications, while out or handed over on return."""
        if not self.scene_on("missed") or not (self.phone_away or self.mono() < self.missed_until):
            return
        mark = notification_seen.fingerprint(note)
        if mark in self.seen_live:
            return
        entry = missed.who(note)
        if entry:
            self.seen_live.append(mark)
            self.missed.append(entry)
            del self.missed[:-200]

    def wants_missed(self) -> bool:
        return self.scene_on("missed") and self.mono() < self.missed_until

    def came_home(self) -> None:
        """Take what the phone hands over, then show it (after the welcome card)."""
        self.missed_until = self.mono() + self.missed_wait
        self.missed_expires = self.mono() + MISSED_KEEP
        self.missed_due = True

    async def clear_missed(self) -> None:
        self.missed, self.missed_due = [], False
        await self.link.send({"cmd": "MISSED", "list": []})

    async def missed_tick(self) -> None:
        if self.phone_away or not self.missed:
            return
        if self.mono() >= self.missed_expires or not self.scene_on("missed"):
            if self.controller.screen == "MISSED":
                await self.close_info()
            else:
                await self.clear_missed()
            return
        if self.missed_due and self.mono() >= self.missed_until and not self.busy():
            self.missed_due = False
            await self.link.send({"cmd": "MISSED", "list": missed.summary(self.missed)})
            self.missed_shown_at = self.mono()
            await self.show_info("MISSED")

    # --- Away, voice, sunrise ---

    async def send_away(self, force: bool = False) -> None:
        if self.has_scenes and (force or self.phone_away != self.sent_away):
            if await self.link.send({"cmd": "AWAY", "on": self.phone_away}):
                self.sent_away = self.phone_away

    def voice_command(self) -> dict:
        if self.speaking:
            return {"cmd": "VOICE_STATE", "state": "SPEAKING", "subtitle": self.voice_line}
        return {"cmd": "VOICE_STATE", "state": "IDLE"}

    def about_hidden(self, text: str) -> bool:
        """A line naming a hidden item never goes on the screen."""
        said = f" {re.sub(r'[^a-z0-9]+', ' ', fit(text, 2000).lower())} "
        if fit(notifier.HIDDEN_TITLE, 100).lower() in fit(text, 2000).lower():
            return True
        for item in self.items():
            title = re.sub(r"[^a-z0-9]+", " ", fit(str(item.get("title") or ""), 200).lower()).strip()
            if title and item_shape.is_hidden(item) and f" {title} " in said:
                return True
        return False

    async def voice(self, text: str) -> None:
        """Sage started saying `text` out loud, or stopped ("")."""
        line = fit(text, 2000)
        if len(line) > SUBTITLE_LEN:
            line = line[:SUBTITLE_LEN + 1].rsplit(" ", 1)[0][:SUBTITLE_LEN]
        if line and self.scene_on("voice") and not self.busy() and not await asyncio.to_thread(self.about_hidden, text):
            self.speaking, self.voice_line = True, line
        elif self.speaking:
            self.speaking = False
        else:
            return
        await self.link.send(self.voice_command())

    async def sunrise_off(self) -> None:
        if self.sunrise:
            self.sunrise = None
            await self.link.send({"cmd": "SUNRISE", "left_s": 0, "total_s": 0})

    async def sunrise_tick(self) -> bool:
        """Start or cancel the dawn before the next alarm. True while one is on."""
        if not self.has_scenes or self.alarms.ringing:
            return False   # it rang: stop_alarm ends the dawn
        now = self.now()
        minutes = self.settings["alarm"]["sunriseMinutes"]
        alarm = self.alarms.next(now)
        want, left = None, 0
        # A snooze (rings at another time than it is set for) gets no dawn.
        if alarm and minutes and not self.phone_away and (alarm.rings_at.hour, alarm.rings_at.minute) == (alarm.h, alarm.m):
            left = int((alarm.rings_at - now).total_seconds())
            if 0 < left <= minutes * 60:
                want = (alarm.key, minutes)
        if want == self.sunrise:
            return want is not None
        # Its time has just come and ring() hasn't picked it up yet: leave it.
        if self.sunrise and self.sunrise_at and 0 <= (now - self.sunrise_at).total_seconds() < 10 \
                and any(a.key == self.sunrise[0] for a in self.alarms.alarms):
            return True
        if want is None:
            await self.sunrise_off()
            return False
        if await self.link.send({"cmd": "SUNRISE", "left_s": left, "total_s": minutes * 60}):
            self.sunrise, self.sunrise_at = want, alarm.rings_at
        return True
