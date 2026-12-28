"""
desk.py - everything the desk clock does, run inside Sage's server.

The clock only draws and reports button presses; this decides what it shows:

- The time and the next alarm, and the Today list on its Tasks screen, kept
  current as items change anywhere (every /ws event reaches on_event).
- Alarms (Sage reminders labelled "alarm", see alarms.py) ring on the second.
  While one rings, RIGHT snoozes it and any other button stops it (both can
  be changed in Sage, like every button: see desk/settings.py).
- Reminders you get while you're home appear as a card with Tomorrow, Done
  and Snooze under LEFT, OK and RIGHT. Away from home they go
  to the phone as before (Sage's notifier asks clock_reminder first).
- The phone's notifications appear as cards, and what it's playing shows on
  the now-playing screen with its cover (so does Spotify on the Pi, and LUMO
  turns to it by itself while that plays, unless it's switched off), where LEFT, OK and RIGHT are
  previous, play/pause and next. Each song is looked up once (song.py): its
  genre, tempo and a few facts (SONG_INFO), and its lyrics, sent a line at
  a time as the song reaches them (LYRIC).
- Welcome back: when the phone comes home after a while out, a card says
  so (Settings: welcome) with what's on today and the next alarm.
- Firmware updates over Wi-Fi (ota.py): a build GitHub made from a merged
  change goes to the clock when it isn't busy.
- Weather and the Pi's vitals.
- The next day's alarms go to the clock too (ALARMS), so firmware 2.0 can
  ring them itself while it can't reach the Pi. Firmware 2.10 says what it
  did with them while it was cut off (offline_reports), so an alarm stopped
  on the clock isn't rung again, and a snooze carries over.
- Settings changed in Sage (desk/settings.py) apply at once, and Sage can
  press the clock's buttons itself (press).
- The LUMO page in Sage runs a timer and a stopwatch here (tools.py) and
  shows them on the clock (firmware 2.8), keeps the World screen's places,
  dims everything at night, and can ring a tone, flash the clock to find it
  or restart it. Whatever it changes is announced as DESK_STATE, so an open
  page follows along.
- Firmware 2.25's extras (scenes.py): ticking tasks and focus sessions on the
  clock, the next event, rain, what you missed, Sage's words and a sunrise
  before the alarm.
- Acting with Sage and Herald (together.py): night look while asleep, phone
  cards held, Herald told about focus sessions, Today after the briefing.
"""

import asyncio
import datetime
import logging
import time
from typing import Any, Awaitable, Callable, List, Optional, Set

import item_actions
import notification_seen
import notifier
from desk import ambient, art, depth, gallery as desk_gallery, settings as desk_settings, song, today
from desk.alarms import TONE_CYCLE_MS, Alarms, is_alarm
from desk.ota import ALARM_MARGIN_MINUTES, FirmwareUpdates
from desk.scenes import INFO_SCREENS, MISSED_READ_SECONDS, SCENE_ACTIONS, Scenes
from desk.together import Together
from desk.tools import Stopwatch, Timer
from desk.controller import DeskController, fit

FIT_TEST_SECONDS = 180   # the Fit test pattern goes by itself after this long

log = logging.getLogger("desk")

SOURCE = "desk"

# Set by db_server: called (from the event loop) when an alarm marked "Wake me up"
# is stopped by a person, so Sage can say good morning and read the day.
on_wake: Optional[Callable[[], None]] = None
# Set by db_server: called when an alarm starts ringing (it ends Herald's sleep mode).
on_ring: Optional[Callable[[], None]] = None
# Set by db_server: called with when the running focus work session ends (epoch
# seconds, 0 when none runs) and whether it ran to its end.
on_focus: Optional[Callable[[float, bool], None]] = None
# Set by db_server: toggles Herald keeping quiet for an hour; True when now quiet.
on_quiet: Optional[Callable[[], bool]] = None
# Set by db_server: controls Spotify on the Pi ("prev", "playpause", "next").
on_spotify: Optional[Callable[[str], Awaitable[None]]] = None
WEATHER_EVERY = 30 * 60
REFRESH_EVERY = 60
REMINDER_SNOOZE_MINUTES = 60
# How long a phone notification's card stays up, and an incoming call's.
NOTE_CARD_SECONDS = 20
CALL_CARD_SECONDS = 45
MUSIC_SETTLE_SECONDS = 3     # playing this long before LUMO turns to the now-playing screen
MUSIC_BACK_SECONDS = 10      # stopped this long before it goes back (longer than a gap between songs)
GALLERY_PEEK_SECONDS = 120   # a button press in photo frame mode shows the clock this long
MEDIA_ACTIONS = {"media_previous": "previous", "media_toggle": "toggle", "media_next": "next"}
SPOTIFY_ACTIONS = {"media_previous": "prev", "media_toggle": "playpause", "media_next": "next"}   # spotify.py's names
NIGHT_EVERY = 20
WORLD_EVERY = 15 * 60
# Firmware that draws the timer, stopwatch and world screens, plays the alarm
# tones and takes the haptics and night settings.
TOOLS_FIRMWARE = (2, 8)
# Firmware with the depth face, which shows a picture the Pi draws (depth.py).
DEPTH_FIRMWARE = (2, 9)


class Desk(Scenes, Together):
    def __init__(
        self,
        link,
        now: Callable[[], datetime.datetime],
        phone,
        broadcast: Callable[[dict], Awaitable[None]],
        items: Callable[[], List[dict]] = notifier.open_items,
        actions=item_actions,
        weather: Callable[[], Awaitable[Optional[dict]]] = ambient.fetch_weather,
        cover: Callable[[str, str], Awaitable[Optional[bytes]]] = art.cover,
        song_about: Callable[[str, str], Awaitable[Optional[dict]]] = song.about,
        song_lyrics: Callable[..., Awaitable[list]] = song.lyrics,
        vitals: Optional[ambient.Vitals] = None,
        settings: Optional[dict] = None,
        morning_line: Callable[[], Optional[str]] = lambda: None,
        ota: Optional[FirmwareUpdates] = None,
        completed: Callable[[str], List[dict]] = notifier.completed_since,
        notes: Callable[[], List[dict]] = desk_gallery.load_notes,
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.link = link
        self.now = now
        self.phone = phone
        self.broadcast = broadcast
        self.items = items
        self.actions = actions
        self.fetch_weather = weather
        self.fetch_cover = cover
        self.song_about = song_about
        self.song_lyrics = song_lyrics
        self.vitals = vitals or ambient.Vitals()
        self.morning_line = morning_line
        self.mono = mono
        self._init_scenes(completed)
        self._init_together()
        self._refresh_lock = asyncio.Lock()

        self.settings = settings or desk_settings.defaults()
        self.lights_off = False
        self.fit_test = False          # the Fit test pattern is showing on the clock (firmware 2.15+)
        self.night = False
        self.timer = Timer()
        self.stopwatch = Stopwatch()
        self.sent_world: Optional[dict] = None
        self.controller = DeskController(link, now, next_alarm=self.next_alarm, screens=self.settings["screens"])
        self.controller.screen = self.settings["homeScreen"]
        self.controller.lights = self.lights()
        self.controller.before_button = self.before_button
        self.controller.action_for = self.action_for
        self.controller.other_action = self.other_action
        self.controller.clock_extra = self.clock_extra
        self.controller.lights_extra = self.lights_extra
        self.controller.after_redraw = self.after_redraw
        self.controller.on_screen = self.on_screen

        self.alarms = Alarms(now().tzinfo)
        self.ringing_since = 0.0
        self.today: List[str] = []
        self.today_count = 0   # Sage's items in the Today list (not Radar's line)
        # When the phone was last seen before it went away; None while it's
        # home, or when Sage started with it already gone.
        self.phone_left_at: Optional[float] = None
        self.phone_away = False
        # Photo frame mode: a button press shows the clock until this time.
        self.gallery_peek_until = 0.0
        self.weather: Optional[dict] = None
        self.sent_alarms: Optional[dict] = None
        self.track: Optional[tuple] = None
        self.cover: Optional[bytes] = None
        self.song_info: Optional[dict] = None   # the last SONG_INFO, for a clock that reconnects
        self.lyric_lines: list = []
        self.lyric: str = ""
        self.track_started = 0.0
        # Turning to the now-playing screen while music plays (music_tick).
        self.music_since: Optional[float] = None     # when it started
        self.music_stopped: Optional[float] = None   # when it stopped
        self.music_turned = False                    # this listen already had its turn
        # Spotify on the Pi (sage_music): its song, and what it last reported.
        self.sage_media: dict = {}
        self.sage_raw: tuple = ("", 0, False)
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._refresh_soon = False
        self._tasks: Set[asyncio.Task] = set()
        # The depth face's rows the clock has now (None: it has none, or
        # it redrew and asked again), so each minute only changes go out.
        self.depth_sent: Optional[list] = None
        self._depth_lock = asyncio.Lock()
        link.on_depth_need = self.depth_need
        link.on_offline = self.offline_reports
        self.ota = ota or FirmwareUpdates(link, busy=self.update_blocker, auto=lambda: self.settings["updates"]["auto"],
                                          hold=lambda: self.settings["updates"].get("hold", ""), quiet=self.update_window_wait)
        self.ota.on_change = self.announce
        self.ota.on_flashed = self.firmware_flashed

        self.gallery = desk_gallery.Gallery(
            send_binary=link.send_binary,
            send_json=link.send,
            completed=self.recent_done,
            notes=notes,
            photos_dir=str(desk_gallery.PHOTOS_DIR),
        )
        self.gallery.placed = lambda: self.has_scenes
        self.gallery.configure(self.settings.get("gallery", {}), self.settings["screen"])

    # --- Sage's items ---

    @property
    def legacy(self) -> bool:
        """Firmware 1.x, which draws cards only on its face screen."""
        return str(getattr(self.link, "fw", "") or "").startswith("1.")

    def firmware_at_least(self, version: tuple) -> bool:
        try:
            major, minor = (int(x) for x in str(getattr(self.link, "fw", "") or "").split(".")[:2])
        except ValueError:
            return False
        return (major, minor) >= version

    def takes_cover_strips(self) -> bool:
        """Firmware 2.2 and later take the cover in strips. Older firmware
        restarts on a whole cover (see art.py), so it gets none."""
        return self.firmware_at_least((2, 2))

    @property
    def has_tools(self) -> bool:
        return self.firmware_at_least(TOOLS_FIRMWARE)

    async def send_cover(self) -> None:
        if not self.cover or len(self.cover) != art.FRAME_LEN or not self.takes_cover_strips():
            return
        for strip in art.strips(self.cover):
            if not await self.link.send_binary(strip):
                return

    async def _card_surface(self) -> None:
        if self.legacy and self.controller.screen != "FACE":
            await self.controller.show_screen("FACE")

    def next_alarm(self):
        alarm = self.alarms.next(self.now())
        return (alarm.h, alarm.m) if alarm else None

    async def refresh(self) -> None:
        """Re-read the items: the Today list, the alarms, and the alarm on the face."""
        async with self._refresh_lock:
            await self._refresh()

    async def _refresh(self) -> None:
        items = await asyncio.to_thread(self.items)
        now = self.now()
        self.alarms.tz = now.tzinfo
        before = self.next_alarm()
        was_ringing = self.alarms.ringing
        self.alarms.load(items)
        if was_ringing and not self.alarms.ringing:
            # Deleted, switched off or moved in Sage while it rang: quiet it,
            # and leave the item as it was just saved.
            log.info("Alarm %s changed while ringing; stopping it", was_ringing.id)
            await self.link.send({"cmd": "ALARM_OFF"})
            await self.announce()
        missed = self.alarms.missed(now)
        for alarm in missed:
            log.info("Alarm %s was missed; setting it for next time", alarm.id)
            await self.change(self.actions.set_fields, alarm.id, Alarms.rolled(alarm, now), SOURCE)
        if missed:
            self.alarms.load(await asyncio.to_thread(self.items))
        rows = today.rows(items, now, now.tzinfo)
        self.timed = today.timed(items, now, now.tzinfo)
        lines = [line for _, _, line in rows][:today.MAX_ITEMS]
        self.today_count = len(lines)
        # Radar's line (one trend, one market move) in the morning, when it's
        # switched on in Settings > Radar and there's room under the tasks.
        if now.hour < 12 and len(lines) < today.MAX_ITEMS:
            extra = await asyncio.to_thread(self.morning_line)
            if extra:
                lines.append(fit(extra, today.LINE_LEN))
        await self.update_tally(rows)
        self.today = lines
        await self.send_tasks()
        await self.send_next()
        if self.next_alarm() != before:
            await self.controller.send_clock()
        await self.send_alarms()

    async def send_alarms(self, force: bool = False) -> None:
        """The alarms coming up, for the clock to ring on its own if it
        loses the Pi. Sent when they change."""
        # w and d (firmware 2.11) let it ring each on its own days, however
        # long it stays cut off (Alarms.for_clock).
        command = {"cmd": "ALARMS", "list": self.alarms.for_clock(self.now()), "snooze": self.settings["alarm"]["snoozeMinutes"]}
        if force or command != self.sent_alarms:
            if await self.link.send(command):
                self.sent_alarms = command

    async def change(self, action, item_id: str, *args) -> bool:
        """Run an item_actions change off the event loop and announce it."""
        result = await asyncio.to_thread(action, item_id, *args)
        if not result:
            return False
        await self.broadcast(item_actions.change_event(result[1], item_id, SOURCE))
        return True

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def on_event(self, event: dict) -> None:
        """Every event Sage sends its web clients (EventHub.listeners)."""
        kind = event.get("type")
        if kind == "DESK_STATE":
            return  # our own news, for the web page
        if kind in ("SYNC_APPLIED", "SYNC_CLEARED", "RADAR_UPDATED"):
            if not self._refresh_soon:
                self._refresh_soon = True
                self._spawn(self._refresh_after_burst())
        elif kind == "PHONE_NOTIFICATION":
            note = event.get("notification") or {}
            if self.phone_away:
                self.phone_note(note)
            else:
                self.seen_live.append(notification_seen.fingerprint(note))
            self._spawn(self.show_notification(note))
        elif kind == "PHONE_NOTIFICATION_REMOVED":
            # Read, cleared or answered on the phone: its card goes too.
            self._spawn(self._guard(self.controller.take_down(f"phone:{event.get('id')}")))
        elif kind == "PHONE_MEDIA":
            media = event.get("media") or {}
            if not self.sage_leads(media):
                self._spawn(self.show_media(media))
        elif kind == "SPOTIFY_STATE":
            self.sage_music(event)
        elif kind == "PHONE_STATUS":
            self._spawn(self._guard(self.phone_presence(bool(event.get("home")))))

    async def _refresh_after_burst(self) -> None:
        await asyncio.sleep(0.5)  # a sync batch can send several events at once
        self._refresh_soon = False
        await self._guard(self.refresh())

    # --- Reminders and notifications ---

    def clock_reminder(self, item: dict, message: dict) -> bool:
        """notifier.clock_reminder, called from the notifier's worker thread.
        True means the clock has it and the phone needn't be told."""
        if self.loop is None or not self.link.connected:
            return False
        if is_alarm(item):
            return True  # rung by alarm_loop, on the second
        if self.phone.available and not self.phone.home:
            return False  # you're out: the phone gets it
        asyncio.run_coroutine_threadsafe(self._guard(self.show_reminder(item, message)), self.loop)
        # Without the phone link there's no telling if you're home, so the
        # phone gets it too.
        return bool(self.phone.available)

    async def show_reminder(self, item: dict, message: dict) -> None:
        item_id = item.get("id", "")
        today_date = self.now().date()

        def act(*args):
            return lambda: self._guard(self.change(*args))

        await self._card_surface()
        await self.link.send({"cmd": "HAPTIC", "ms": 300})
        await self.controller.show_card("Reminder", message.get("title") or item.get("title") or "", message.get("body") or "", {
            "LEFT": ("Tomorrow", act(self.actions.move_to_tomorrow, item_id, SOURCE, today_date)),
            "OK": ("Done", act(self.actions.mark_done, item_id, SOURCE)),
            "RIGHT": ("Snooze", act(self.actions.snooze, item_id, SOURCE, REMINDER_SNOOZE_MINUTES)),
        })

    async def show_notification(self, note: dict) -> None:
        """A card for each of the phone's notifications, in the app's colour
        (the clock's light takes it too). LEFT clears it on the phone as well
        when the phone allows that, OK closes it. An incoming call gets
        Decline and Answer instead, and stays while it rings."""
        card = self.controller.card
        # A reminder waiting for an answer, or a ringing alarm, comes first;
        # a newer notification takes over from an older one.
        if (card and not card.tag.startswith("phone:")) or self.alarms.ringing or not self.link.connected:
            return
        note_id = str(note.get("id") or "")
        call = note.get("category") == "incoming call"
        if not call and self.holds_notes():
            return
        offers = note.get("actions") or {}

        def act(positive: bool):
            return lambda: self._guard(self.phone_action(note_id, positive))

        def close():
            return asyncio.sleep(0)

        actions = {}
        if call:
            if offers.get("negative"):
                actions["LEFT"] = ("Decline", act(False))
            if offers.get("positive"):
                actions["RIGHT"] = ("Answer", act(True))
        elif offers.get("negative"):
            actions["LEFT"] = ("Clear", act(False))
        if not (call and actions):
            actions["OK"] = ("Close", close)
        await self._card_surface()
        await self.controller.show_card(
            note.get("app") or "iPhone", note.get("title") or "",
            note.get("message") or ("Calling" if call else ""), actions,
            seconds=CALL_CARD_SECONDS if call else NOTE_CARD_SECONDS,
            color=note.get("color") or "", kind="call" if call else "note",
            tag=f"phone:{note_id}", auto_close=True)

    async def phone_action(self, note_id: str, positive: bool) -> None:
        perform = getattr(self.phone, "perform_action", None)
        if perform and not await perform(note_id, positive):
            log.info("The phone didn't take the %s action for notification %s", "positive" if positive else "negative", note_id)

    async def phone_presence(self, home: bool) -> None:
        """PHONE_STATUS: the phone left (it's been gone a few minutes, see
        phone_link.AWAY_AFTER) or came back. Away starts the gallery;
        back stops it and optionally shows the welcome card."""
        self.phone_away = not home
        if home and self.phone_left_at is not None:
            self.came_home()     # first: the phone is already handing over
        await self.send_away()
        await self.sync_gallery()
        if not home:
            if self.phone_left_at is None:
                self.phone_left_at = getattr(self.phone, "last_seen", 0) or time.time()
            await self.announce()
            return
        left_at, self.phone_left_at = self.phone_left_at, None
        await self.announce()
        welcome = self.settings["welcome"]
        if left_at is None or not welcome["enabled"] or time.time() - left_at < welcome["awayMinutes"] * 60:
            return
        if self.controller.card or self.alarms.ringing or not self.link.connected:
            return
        log.info("Phone back after %d min; welcoming you", (time.time() - left_at) // 60)
        await self._card_surface()
        await self.controller.show_card("Sage", welcome["message"], self.welcome_line())

    def welcome_line(self) -> str:
        """What's on: the first thing on today (Up next), how many more, and the next alarm."""
        n = self.today_count
        if n and self.today:
            more = n - 1
            parts = [f"Up next: {self.today[0]}"] + ([f"{more} more today"] if more else [])
        else:
            parts = [f"{n} thing{'s' if n != 1 else ''} on today" if n else "Nothing else on today"]
        alarm = self.next_alarm()
        if alarm:
            parts.append(f"next alarm {alarm[0]:02d}:{alarm[1]:02d}")
        return ", ".join(parts)

    async def show_media(self, media: dict) -> None:
        track = (media.get("title") or "", media.get("artist") or "")
        shown = track
        if not track[0] and media.get("playing"):
            # Playing, but the phone hasn't said what: name the app rather
            # than let the clock say "Nothing playing".
            shown = (media.get("app") or "Your phone", "Playing")
        await self.link.send({
            "cmd": "SPOTIFY", "title": shown[0], "artist": shown[1],
            "playing": bool(media.get("playing")), **self.song_progress(media, track),
        })
        if track != self.track and track[0]:
            self.track = track
            self.track_started = time.time()
            self.song_info, self.lyric_lines, self.lyric = None, [], ""
            self._spawn(self._guard(self.learn_song(track, media)))
            self.cover = await self.fetch_cover(*track)
            if self.track == track:
                await self.send_cover()

    def sage_music(self, event: dict) -> None:
        """SPOTIFY_STATE: what Spotify on the Pi is doing, in the phone's media shape."""
        player = event.get("player") or {}
        track = player.get("track") or {}
        raw = (track.get("name") or "", track.get("position") or 0,
               bool(event.get("ready") and (player.get("playing") or player.get("buffering"))))
        if raw == self.sage_raw:
            return
        old, was, now = self.sage_media, self.sage_raw, time.time()
        self.sage_raw = raw
        title, position, playing = raw
        elapsed = position / 1000
        if old and was[:2] == raw[:2]:
            # Only play or pause changed: Spotify repeats the last position, so carry on from it.
            elapsed = old["elapsed"] + (now - old["elapsedAt"] if was[2] else 0)
        elif position == was[1]:
            elapsed = 0.0   # a new song, its position not reported yet
        self.sage_media = {
            "title": title, "artist": track.get("artists") or "", "album": track.get("album") or "", "app": "Spotify",
            "playing": playing, "duration": (track.get("duration") or 0) / 1000,
            "elapsed": elapsed, "elapsedAt": now, "rate": 1.0,
        } if title else {}
        self._spawn(self.show_media(self.media()))

    def sage_leads(self, phone: dict) -> bool:
        """Whether the song to show is Sage's own Spotify, not the phone's. A
        phone playing on Sage only says "Listening on Sage"."""
        sage = self.sage_media
        elsewhere = phone.get("playing") and not (phone.get("artist") or "").startswith("Listening on ")
        return bool(sage) and (sage["playing"] or not elsewhere)

    def media(self) -> dict:
        phone = self.phone.media or {}
        return self.sage_media if self.sage_leads(phone) else phone

    async def music_tick(self) -> None:
        """Once a second: turn to the now-playing screen when Spotify plays on
        Sage, and to the clock when it stops. Once per listen, so stepping
        away with the buttons sticks."""
        if not self.link.connected:
            return
        wanted = self.settings["music"]["auto"] and not self.phone_away
        screen = self.controller.screen
        if wanted and self.sage_media.get("playing"):
            self.music_stopped = None
            if self.music_since is None:
                self.music_since = self.mono()
            if not self.music_turned and self.mono() - self.music_since >= MUSIC_SETTLE_SECONDS and not self.music_waits():
                self.music_turned = True
                if screen == "MISSED":
                    await self.clear_missed()
                if screen != "SPOTIFY" or self.gallery.active:
                    await self.controller.show_screen("SPOTIFY")
            return
        self.music_since = None
        if not self.music_turned:
            return
        if self.music_stopped is None:
            self.music_stopped = self.mono()
        if wanted and self.mono() - self.music_stopped < MUSIC_BACK_SECONDS or self.busy() or screen in INFO_SCREENS:
            return
        self.music_turned, self.music_stopped = False, None
        if screen == "SPOTIFY":
            await self.controller.show_screen("CLOCK")
            if self.gallery.active:
                await self.gallery.show_current()

    def music_up(self) -> bool:
        """The now-playing screen has the clock because music plays."""
        return self.music_turned and self.controller.screen == "SPOTIFY"

    def music_waits(self) -> bool:
        """Something on the screen that music shouldn't cover yet."""
        screen = self.controller.screen
        return (self.busy() or self.timer.state == "done" or screen == "RAIN" or self.brief_until is not None
                or screen == "MISSED" and self.mono() - self.missed_shown_at < MISSED_READ_SECONDS
                or screen == "TIMER" and self.timer.state == "running"
                or screen == "STOPWATCH" and self.stopwatch.state == "running")

    async def learn_song(self, track: tuple, media: dict) -> None:
        """Look the song up (genre, tempo, facts, lyrics) and, while it's
        still playing, tell the clock and follow the lyrics."""
        # The phone sends the length a moment after the title, so wait a beat for it.
        await asyncio.sleep(1.0)
        if self.track != track:
            return
        media = {**media, **self.media()} if self.media().get("title") == track[0] else media
        duration = media.get("duration") or 0
        about, lines = await asyncio.gather(
            self._guard(self.song_about(*track, album=media.get("album") or "", duration=duration, app=media.get("app") or "")),
            self._guard(self.song_lyrics(*track, duration)))
        if self.track != track:
            return
        about = about or {}
        self.lyric_lines = lines or []
        self.song_info = {
            "cmd": "SONG_INFO", "title": track[0], "genre": about.get("genre", ""),
            "bpm": about.get("bpm", 0), "energy": about.get("energy", 0.5),
            "facts": about.get("facts", []), "lyrics": bool(self.lyric_lines),
        }
        await self.link.send(self.song_info)
        while self.lyric_lines and self.track == track:
            await self._guard(self.follow_lyrics(track))
            await asyncio.sleep(0.2)

    def song_position(self) -> Optional[float]:
        """Seconds into the song, from the phone's last report, or None when
        it hasn't said since this song started."""
        media = self.media()
        elapsed, heard = media.get("elapsed"), media.get("elapsedAt") or 0
        if elapsed is None or heard < self.track_started - 2:
            return None
        moving = (time.time() - heard) * (media.get("rate") or 0) if media.get("playing") else 0
        return elapsed + moving

    async def follow_lyrics(self, track: tuple) -> None:
        position = self.song_position()
        # A touch early, so the line lands on the clock as it's sung.
        index = song.line_at(self.lyric_lines, position + 0.25) if position is not None else -1
        line = self.lyric_lines[index][1] if index >= 0 else ""
        if line != self.lyric and self.track == track:
            self.lyric = line
            await self.link.send({"cmd": "LYRIC", "title": track[0], "line": line})

    # --- Alarms ---

    async def ring(self) -> None:
        now = self.now()
        alarm = self.alarms.ringing
        if alarm is None:
            alarm = self.alarms.due(now)
            if alarm is None:
                return
            log.info("Alarm ringing: %02d:%02d %s", alarm.h, alarm.m, alarm.title)
            self.ringing_since = now.timestamp()
            if on_ring is not None:
                try:
                    on_ring()
                except Exception as e:
                    log.warning("Ring hook failed: %s", e)
            await self.controller.clear_card()
            await self.voice("")
            await self.link.send(self.ring_command())
            await self.announce()
        elif now.timestamp() - self.ringing_since > self.settings["alarm"]["ringMinutes"] * 60:
            await self.stop_alarm(snooze=False, woke=False)  # rang itself out: nobody woke

    def ring_command(self) -> dict:
        """ALARM_RING with the alarm's name and sound (firmware 2.6 rings its
        one pattern and ignores the rest)."""
        alarm = self.alarms.ringing
        defaults = self.settings["alarm"]
        return {
            "cmd": "ALARM_RING",
            "label": fit(alarm.title if alarm else "Alarm", 27),
            "tone": (alarm and alarm.tone) or defaults["tone"],
            "volume": alarm.volume if alarm and alarm.volume is not None else defaults["volume"],
            "snooze": self.snooze_minutes(alarm),
        }

    def snooze_minutes(self, alarm) -> int:
        return (alarm and alarm.snooze) or self.settings["alarm"]["snoozeMinutes"]

    async def stop_alarm(self, snooze: bool, woke: bool = True) -> None:
        alarm, self.alarms.ringing = self.alarms.ringing, None
        await self.link.send({"cmd": "ALARM_OFF"})
        await self.sunrise_off()
        if alarm is None:
            return
        if woke and not snooze and alarm.wake and on_wake is not None:
            try:
                on_wake()
            except Exception as e:
                log.warning("Wake-up briefing failed: %s", e)
        now = self.now()
        fields = Alarms.snoozed(now, self.snooze_minutes(alarm)) if snooze else Alarms.rolled(alarm, now)
        await self.change(self.actions.set_fields, alarm.id, fields, SOURCE)
        await self.announce()

    async def offline_reports(self, reports: list) -> None:
        """What the clock did by itself while it couldn't reach the Pi
        (firmware 2.10): {"a": "stop" | "snooze" | "timeout", "h": 7, "m": 0,
        "ago": seconds} for an alarm it rang, {"a": "timer_stop"} for a
        finished timer it was told to be quiet."""
        now = self.now()
        for report in reports:
            action = report.get("a")
            ago = report.get("ago") if isinstance(report.get("ago"), int) and not isinstance(report.get("ago"), bool) else 0
            at = now - datetime.timedelta(seconds=max(0, min(ago, 86400)))
            if action == "timer_stop":
                if self.timer.state == "done":
                    await self.timer_do("cancel")
                continue
            if action not in ("stop", "snooze", "timeout"):
                continue
            h, m = report.get("h"), report.get("m")
            log.info("The clock %s an alarm at %s:%s by itself, %ss ago", {"stop": "stopped", "snooze": "snoozed", "timeout": "gave up on"}[action], h, m, ago)
            ringing = self.alarms.ringing
            rang_at = {(ringing.h, ringing.m)} if ringing else set()
            if ringing and ringing.rings_at:
                rang_at.add((ringing.rings_at.hour, ringing.rings_at.minute))
            if (h, m) in rang_at:
                await self.stop_alarm(snooze=action == "snooze", woke=action == "stop")
                continue
            # The Pi wasn't ringing it: it was down, or its own ring had ended.
            alarm = next((a for a in self.alarms.alarms if a.rings_at and (a.rings_at.hour, a.rings_at.minute) == (h, m)
                          and at - datetime.timedelta(hours=2) <= a.rings_at <= now + datetime.timedelta(minutes=1)), None)
            if alarm is None and action == "snooze":
                # The Pi came back after the alarm's time and has already set
                # it for next time (or switched a one-off off): the snooze
                # still stands if it hasn't run out.
                alarm = next((a for a in self.alarms.alarms if (a.h, a.m) == (h, m) and (not a.rings_at or a.rings_at > now)), None)
                if alarm is not None and at + datetime.timedelta(minutes=self.snooze_minutes(alarm)) > now:
                    await self.change(self.actions.set_fields, alarm.id, Alarms.snoozed(at, self.snooze_minutes(alarm)), SOURCE)
                continue
            if alarm is None:
                continue
            self.alarms._rung.add(alarm.key)   # the clock has rung this one
            fields = Alarms.snoozed(at, self.snooze_minutes(alarm)) if action == "snooze" else Alarms.rolled(alarm, now)
            await self.change(self.actions.set_fields, alarm.id, fields, SOURCE)
        await self.announce()

    # --- Buttons and screens ---

    async def before_button(self, button: str, remote: bool = False) -> bool:
        self.brief_until = None   # you've taken over: the Today list stays
        if self.alarms.ringing:
            action = desk_settings.action_for(self.settings, button, self.controller.screen, ringing=True)
            if action in ("snooze_alarm", "stop_alarm"):
                await self.stop_alarm(snooze=action == "snooze_alarm")
            return True  # a ringing alarm takes every button, even a locked clock's
        if self.timer.state == "done":
            if self.timer.focus and self.has_scenes and (remote or not self.settings["buttons"]["locked"]):
                await self.focus_done_button(button)
            else:
                await self.timer_do("cancel")
            return True  # any button stops a finished timer
        if self.controller.screen in INFO_SCREENS and button in ("LEFT", "OK", "RIGHT") and not self.card_up() \
                and (remote or not self.settings["buttons"]["locked"]):
            await self.close_info()
            return True
        if self.gallery.active and not self.phone_away and not self.music_up():
            # Photo frame mode: a press brings the clock back for a while.
            peeking = time.time() < self.gallery_peek_until
            self.gallery_peek_until = time.time() + GALLERY_PEEK_SECONDS
            if not peeking and not self.controller.card:
                await self.controller.show_screen(self.controller.screen)
                return True  # the first press only wakes the clock
        return self.settings["buttons"]["locked"] and not remote

    def action_for(self, button: str) -> str:
        action = desk_settings.action_for(self.settings, button, self.controller.screen, ringing=False)
        if action in SCENE_ACTIONS and not self.has_scenes:
            # An older clock keeps what the button did before these came.
            action = self.settings["buttons"]["map"]["default"].get(button, "none")
            return "none" if action in SCENE_ACTIONS else action
        return action

    async def other_action(self, action: str) -> None:
        if action in MEDIA_ACTIONS:
            if on_spotify is not None and self.sage_leads(self.phone.media or {}):
                await self._guard(on_spotify(SPOTIFY_ACTIONS[action]))
            else:
                await self.phone.send_command(MEDIA_ACTIONS[action])
        elif action == "lights_toggle":
            self.lights_off = not self.lights_off
            self.controller.lights = self.lights()
            await self.controller.send_lights()
        elif action in ("snooze_alarm", "stop_alarm") and self.alarms.ringing:
            await self.stop_alarm(snooze=action == "snooze_alarm")
        elif action.startswith("timer_"):
            await self.timer_do({"timer_toggle": "toggle", "timer_cancel": "cancel", "timer_add_minute": "add"}[action], seconds=60)
        elif action.startswith("stopwatch_"):
            await self.stopwatch_do(action.split("_", 1)[1])
        elif action == "herald_quiet" and on_quiet is not None:
            await self.quiet_button(on_quiet)
        elif action in SCENE_ACTIONS and self.has_scenes:
            if action == "focus_start":
                await self.focus_start()
            elif action == "focus_toggle":
                await self.focus_toggle()
            else:
                await self.task_action(action)

    async def press(self, button: str) -> None:
        """A press sent from Sage: the same as the clock's own button, but
        never refused by the lock."""
        await self.controller.on_button(button, remote=True)

    # --- Settings ---

    def lights(self) -> dict:
        if self.lights_off:
            return {"mode": "OFF", "brightness": 0}
        if self.night:
            night = self.settings["night"]
            out = {"mode": night["lightsMode"], "brightness": night["brightness"]}
        else:
            out = {k: v for k, v in self.settings["lights"].items() if k != "scenes"}
        if out["mode"] == "PHOTO":  # the depth photo's main colour; warm white without one
            hue = depth.ring_hue()
            out = {"mode": "COLOR", "brightness": out["brightness"], "hue": hue} if hue is not None \
                else {"mode": "WARM", "brightness": out["brightness"]}
        return out

    def lights_extra(self) -> dict:
        return {"press": self.settings["lights"]["scenes"]["press"]} if self.has_scenes else {}

    async def photo_changed(self) -> None:
        """A new depth photo or crop: the face, and the ring if it follows the photo."""
        await self.send_depth()
        lights = self.lights()
        if lights != self.controller.lights:
            self.controller.lights = lights
            if self.link.connected:
                await self.controller.send_lights()

    async def send_haptics(self) -> None:
        """The haptics: strength (firmware 2.7+, kept in flash, one tick when
        it changes) and which events knock (2.8+). Older firmware ignores it."""
        haptics = self.settings["haptics"]
        await self.link.send({"cmd": "HAPTICS", "strength": haptics["strength"],
                              "buttons": haptics["buttons"], "notify": haptics["notifications"]})

    async def send_brightness(self) -> bool:
        """The screen brightness, 10-100 (firmware 2.23+, kept in flash). Older
        firmware has a backlight fixed at full and ignores this."""
        if not self.link.connected or not self.firmware_at_least((2, 23)):
            return False
        return await self.link.send({"cmd": "BRIGHTNESS", "level": self.settings["screen"]["brightness"]})

    async def send_fit(self) -> bool:
        """The case window and the Even Frame / island switches (firmware 2.15+,
        kept in flash), with the Fit test on or off. Older firmware has none."""
        if not self.link.connected or not self.firmware_at_least((2, 15)):
            return False
        screen = self.settings["screen"]
        return await self.link.send({"cmd": "FIT", "l": screen["left"], "r": screen["right"], "t": screen["top"],
                                     "b": screen["bottom"], "frame": screen["frame"], "island": screen["island"],
                                     "test": self.fit_test})

    async def _fit_test_timeout(self) -> None:
        await asyncio.sleep(FIT_TEST_SECONDS)
        if self.fit_test:
            self.fit_test = False
            await self.send_fit()

    def gallery_wanted(self) -> bool:
        """Away mode shows the gallery while the phone is out; photo frame
        mode ("always") shows it whether you're home or not."""
        g = self.settings.get("gallery", {})
        if not g.get("enabled"):
            return False
        return g.get("mode", "away") == "always" or self.phone_away

    async def sync_gallery(self) -> None:
        """Start or stop the gallery to match the settings and the phone."""
        if self.gallery_wanted():
            if self.gallery.active or not self.link.connected:
                return
            self.gallery.configure(self.settings.get("gallery", {}), self.settings["screen"])
            self.gallery.start()
            self.gallery_peek_until = 0.0
            await self.gallery.show_current()
            log.info("Gallery started (%s)", "away" if self.phone_away else "photo frame")
        elif self.gallery.active:
            self.gallery.stop()
            if self.link.connected and not self.controller.card:
                await self.controller.show_screen(self.settings["homeScreen"])
            log.info("Gallery stopped, back to the clock")

    def clock_extra(self) -> dict:
        """How to show the time, sent with every CLOCK (firmware 1.6 ignores
        these; LUMO 2 draws the clock styles from them)."""
        clock = self.settings["clock"]
        style = self.settings["night"]["face"] if self.night and self.settings["night"]["face"] else clock["style"]
        extra = {"style": style, "hour24": clock["hour24"], "show_seconds": clock["seconds"]}
        if clock["secondZone"]:
            from zoneinfo import ZoneInfo
            there = self.now().astimezone(ZoneInfo(clock["secondZone"]))
            extra.update({"zone2": clock["secondZone"].rsplit("/", 1)[-1].replace("_", " "),
                          "zone2_h": there.hour, "zone2_m": there.minute})
        return extra

    async def apply_settings(self, new: dict) -> None:
        """Use settings just saved in Sage, and show them on the clock now."""
        self.settings = new
        self.gallery.configure(new.get("gallery", {}), new["screen"])
        self.night = self.night_now()
        self.controller.screens = new["screens"]
        self.controller.lights = self.lights()
        if not self.link.connected:
            if self.controller.screen not in new["screens"]:
                self.controller.screen = new["homeScreen"]
            return
        await self.controller.send_lights()
        await self.send_haptics()
        await self.send_fit()
        await self.send_brightness()
        await self.controller.send_clock()
        await self.send_alarms()
        await self.send_tool_settings(force=True)
        await self.send_next()
        await self.rain_tick()
        if self.controller.screen not in new["screens"] and not self.controller.card:
            await self.controller.show_screen(new["homeScreen"])
        await self.sync_gallery()

    async def on_screen(self, screen: str) -> None:
        self.depth_sent = None  # a new screen; the clock asks again if it's the face
        if screen != "TASKS" and self.sel_id is not None:
            await self.select(None)
        if screen == "SYSTEM":
            await self.link.send(self.vitals.command())

    async def after_redraw(self) -> None:
        """The rest of what a freshly connected clock needs."""
        self.depth_sent = None
        self.holding_tasks = False
        if self.has_scenes:
            await self.recount()
        await self.send_tasks(force=True)
        await self.send_haptics()
        await self.send_fit()
        await self.send_brightness()
        await self.send_alarms(force=True)
        if self.weather:
            await self.link.send(self.weather_command())
        if not self.track and self.media().get("playing"):
            await self.show_media(self.media())  # playing, title not known yet
        if self.track:
            await self.show_media(self.media())
            await self.send_cover()
            if self.song_info:
                await self.link.send(self.song_info)
                if self.lyric:
                    await self.link.send({"cmd": "LYRIC", "title": self.track[0], "line": self.lyric})
        if self.alarms.ringing:
            await self.link.send(self.ring_command())
        await self.send_tool_settings(force=True)
        if self.has_tools:
            await self.link.send(self.timer.command())
            await self.link.send(self.stopwatch.command())
        await self.scenes_redraw()
        if self.gallery.active:
            await self.gallery.show_current()
        else:
            await self.sync_gallery()

    # --- The LUMO page: timer, stopwatch, world, night, haptics, device ---

    def world_command(self) -> dict:
        """The World screen's places, each as minutes ahead of the time here."""
        now = self.now()
        here = now.utcoffset() or datetime.timedelta(0)
        zones = []
        from zoneinfo import ZoneInfo
        for name in self.settings["world"]["zones"]:
            there = now.astimezone(ZoneInfo(name)).utcoffset() or datetime.timedelta(0)
            zones.append({"name": fit(name.rsplit("/", 1)[-1].replace("_", " "), 15),
                          "offset": int((there - here).total_seconds() // 60)})
        return {"cmd": "WORLD", "zones": zones}

    async def send_tool_settings(self, force: bool = False) -> None:
        """World places and night, for firmware 2.8 and later. The
        places are re-sent when an offset changes (summer time)."""
        if not self.has_tools:
            return
        world = self.world_command()
        if force or world != self.sent_world:
            if await self.link.send(world):
                self.sent_world = world
        if force:
            await self.link.send(self.night_command())

    def night_command(self) -> dict:
        command = {"cmd": "NIGHT", "on": self.night}
        if self.has_scenes:
            command["screen"] = self.settings["night"]["screenBrightness"]
        return command

    async def night_tick(self) -> None:
        night = self.night_now()
        if night == self.night:
            return
        self.night = night
        log.info("Night mode %s", "on" if night else "off")
        self.controller.lights = self.lights()
        if self.link.connected:
            await self.controller.send_lights()
            await self.controller.send_clock()
            if self.has_tools:
                await self.link.send(self.night_command())
        await self.announce()

    async def timer_do(self, action: str, seconds: int = 0, label: str = "") -> None:
        """start, pause, resume, toggle, add or cancel. Raises ValueError for
        a timer that can't be set."""
        timer = self.timer
        if action == "start":
            timer.start(seconds, label)
        elif action == "add":
            timer.add(seconds or 60)
        elif action in ("pause", "resume", "toggle", "cancel"):
            getattr(timer, action)()
        else:
            raise ValueError(f"Unknown timer action {action!r}.")
        if self.has_tools:
            await self.link.send(timer.command())
            if action == "start" and self.controller.screen != "TIMER" and not self.controller.card:
                await self.controller.show_screen("TIMER")
        await self.announce()

    async def stopwatch_do(self, action: str) -> None:
        """start, pause, toggle, lap or reset."""
        if action not in ("start", "pause", "toggle", "lap", "reset"):
            raise ValueError(f"Unknown stopwatch action {action!r}.")
        getattr(self.stopwatch, action)()
        if self.has_tools:
            await self.link.send(self.stopwatch.command())
            if action == "start" and self.controller.screen != "STOPWATCH" and not self.controller.card:
                await self.controller.show_screen("STOPWATCH")
        await self.announce()

    async def tools_tick(self) -> None:
        change = self.timer.tick()
        # Before any await, so a break can't start ahead of "it's done".
        focus = self.focus_change()
        if focus and on_focus is not None:
            try:
                on_focus(*focus)
            except Exception as e:
                log.warning("Focus hook failed: %s", e)
        await self.brief_tick()
        if change:
            if change == "done":
                log.info("Timer done: %s", self.timer.label or "timer")
            if self.has_tools:
                await self.link.send(self.timer.command())
            await self.announce()

    async def ringing_do(self, action: str) -> bool:
        """Snooze or stop a ringing alarm from Sage. False when none rings."""
        if not self.alarms.ringing:
            return False
        await self.stop_alarm(snooze=action == "snooze")
        return True

    async def device_do(self, action: str, tone: str = "", volume: int = 0) -> bool:
        """identify (flash and knock), restart, display_reset, or tone (play one cycle of an
        alarm sound). False when no clock is there to do it."""
        if not self.link.connected:
            return False
        if action == "identify":
            return await self.link.send({"cmd": "IDENTIFY"})
        if action == "restart":
            return await self.link.send({"cmd": "REBOOT"})
        if action in ("backlight_on", "backlight_off"):
            # GPIO20 high or low (firmware 2.22): a wiring test for the display's LED pin.
            if not self.firmware_at_least((2, 22)):
                raise ValueError("The backlight test needs firmware 2.22 or later.")
            return await self.link.send({"cmd": "BACKLIGHT", "on": action == "backlight_on"})
        if action == "display_reset":
            # Start the screen controller over, no reboot (firmware 2.21).
            if not self.firmware_at_least((2, 21)):
                raise ValueError("Reinitialize display needs firmware 2.21 or later.")
            return await self.link.send({"cmd": "DISPLAY_RESET"})
        if action == "tone":
            # One cycle of the sound, then quiet (firmware 2.11). Older
            # firmware ignores cycles and plays for seconds instead.
            tone = tone or self.settings["alarm"]["tone"]
            seconds = -(-TONE_CYCLE_MS.get(tone, 2000) // 1000)
            return await self.link.send({"cmd": "TONE", "tone": tone, "volume": volume if volume else self.settings["alarm"]["volume"],
                                         "cycles": 1, "seconds": seconds})
        if action in ("fit_test", "fit_test_off"):
            if not self.firmware_at_least((2, 15)):
                raise ValueError("The Fit test needs firmware 2.15 or later.")
            self.fit_test = action == "fit_test"
            sent = await self.send_fit()
            if self.fit_test:
                self._spawn(self._fit_test_timeout())    # it never stays up for long
            return sent
        raise ValueError(f"Unknown device action {action!r}.")

    def state(self) -> dict:
        """What the LUMO page shows live."""
        ringing = self.alarms.ringing
        return {
            "screen": self.controller.screen,
            "night": self.night,
            "lightsOff": self.lights_off,
            "fitTest": self.fit_test,
            "screenFitSupported": self.firmware_at_least((2, 15)),
            "brightnessSupported": self.firmware_at_least((2, 23)),
            "toolsSupported": self.has_tools,
            "ringing": {"id": ringing.id, "label": ringing.title, "since": int(self.ringing_since * 1000)} if ringing else None,
            "timer": self.timer.describe(),
            "stopwatch": self.stopwatch.describe(),
            "updates": self.ota.status(),
            "gallery": {"active": self.gallery.active, "mode": self.settings.get("gallery", {}).get("mode", "away"),
                        "peeking": self.gallery.active and time.time() < self.gallery_peek_until,
                        "slide": self.gallery.index, "total": len(self.gallery.slides)},
        }

    def update_blocker(self) -> str:
        """Why the clock shouldn't take a firmware update right now ("" if it can)."""
        if self.alarms.ringing:
            return "an alarm is ringing"
        if self.timer.state in ("running", "done"):
            return "a timer is running"
        if self.controller.card:
            return "a card is waiting for an answer"
        now = self.now()
        alarm = self.alarms.next(now)
        if alarm and (alarm.rings_at - now).total_seconds() < ALARM_MARGIN_MINUTES * 60:
            return "an alarm is due soon"
        return ""

    def update_window_wait(self) -> str:
        """Why automatic updates wait for their window ("" inside it)."""
        window = self.settings["updates"].get("window", "")
        now = self.now()
        if desk_settings.in_window(window, now.hour, now.minute):
            return ""
        return f"automatic updates wait for {window.replace('-', '–')}"

    async def hold_firmware(self, held: str) -> None:
        """Hold automatic updates on `held` ("" lets them go again)."""
        if self.settings["updates"].get("hold", "") == held:
            return
        self.settings = await asyncio.to_thread(desk_settings.save, {"updates": {"hold": held}})
        await self.announce()

    async def firmware_flashed(self, fw: str) -> None:
        """LUMO came back on a version Sage didn't send (a USB flash): hold
        updates there, so the flash isn't replaced a few seconds later."""
        await self.hold_firmware(fw)

    async def announce(self) -> None:
        await self.broadcast({"type": "DESK_STATE", "state": self.state()})

    # --- The depth face (firmware 2.9) ---

    def depth_active(self) -> bool:
        """The clock is showing the depth face, so it takes the picture."""
        return (self.link.connected and self.firmware_at_least(DEPTH_FIRMWARE)
                and self.controller.screen == "CLOCK" and self.clock_extra()["style"] == "depth")

    async def depth_need(self) -> None:
        """The clock opened the face (or lost the picture): send all of it."""
        self.depth_sent = None
        await self.send_depth()

    async def send_depth(self) -> None:
        """The rows of the depth face that changed since the last send. With
        no photo nothing goes, and the clock keeps showing Monolith."""
        async with self._depth_lock:
            if not self.depth_active():
                self.depth_sent = None
                return
            hour24 = self.settings["clock"]["hour24"]
            rows = await asyncio.to_thread(depth.clock_frame, self.now(), hour24)
            if rows is None:
                return
            for message in depth.strips(rows, self.depth_sent):
                if not await self.link.send_binary(message):
                    self.depth_sent = None
                    return
            self.depth_sent = rows

    async def depth_minutes(self) -> None:
        """Just after each minute turns, the new time for a clock that has the picture."""
        while True:
            now = self.now()
            await asyncio.sleep(60 - now.second - now.microsecond / 1_000_000 + 0.3)
            if self.depth_sent is not None:
                await self._guard(self.send_depth())

    # --- Running ---

    async def _guard(self, coro) -> Any:
        try:
            return await coro
        except Exception:
            log.exception("Desk clock job failed")

    async def _every(self, seconds: float, job: Callable[[], Awaitable[None]]) -> None:
        while True:
            await self._guard(job())
            await asyncio.sleep(seconds)

    async def update_weather(self) -> None:
        weather = await self.fetch_weather()
        if not weather:
            return   # couldn't be reached: keep the last
        self.rain_hours = weather.get("hours", self.rain_hours)
        self.weather = {k: v for k, v in weather.items() if k != "hours"}
        command = self.weather_command()
        if command != self.sent_weather and await self.link.send(command):
            self.sent_weather = command

    async def ambient(self) -> None:
        """Every two seconds: the vitals while they're on screen."""
        if self.link.connected and self.controller.screen == "SYSTEM":
            await self.link.send(self.vitals.command())

    async def gallery_tick(self) -> None:
        """Advance the gallery slide when active. A card, a ringing alarm or
        a peek at the clock (photo frame mode) holds it."""
        if not self.gallery.active or not self.link.connected:
            return
        if self.controller.card or self.alarms.ringing or time.time() < self.gallery_peek_until or self.music_up() \
                or self.controller.screen in INFO_SCREENS:
            return
        await self.gallery.advance()

    async def _gallery_loop(self) -> None:
        """Run the gallery on its own interval (it changes with settings)."""
        while True:
            await asyncio.sleep(max(10, self.gallery.interval))
            await self._guard(self.gallery_tick())

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        await asyncio.gather(
            self.controller.tick_forever(),
            self.depth_minutes(),
            self._every(1, self.ring),
            self._every(1, self.tools_tick),
            self._every(1, self.music_tick),
            self._every(1, self.scene_tick),
            self._every(NIGHT_EVERY, self.night_tick),
            self._every(WORLD_EVERY, self.send_tool_settings),
            self._every(REFRESH_EVERY, self.refresh),
            self._every(WEATHER_EVERY, self.update_weather),
            self._every(2, self.ambient),
            self._every(30, self.ota.tick),
            self._gallery_loop(),
        )
