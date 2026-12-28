"""
together.py - LUMO acting with Sage and Herald, as part of the Desk (desk.py).

The night look while Day Sense says you're asleep, no phone cards while asleep,
on a call or focusing, telling Herald when a focus session runs, the Today list
after the full briefing, and keeping Herald quiet from a button. Each has a
switch in settings["herald"] (the button is in the button map).
"""

import asyncio
import logging
import time
from typing import Callable, Optional, Tuple

from desk import settings as desk_settings
from desk.scenes import INFO_SCREENS

log = logging.getLogger("desk")

BRIEF_SECONDS = 45        # the Today list stays up this long after the briefing
QUIET_CARD_SECONDS = 5
FOCUS_DRIFT = 2           # the session's end moving this little isn't news


class Together:
    """Mixed into Desk, which has now, mono, settings, timer, controller and so on."""

    def _init_together(self) -> None:
        self.asleep = False
        self.on_call = False
        self.focus_sent = 0.0                        # the session end Herald was told
        self.brief_until: Optional[float] = None     # while the briefing's Today list is up

    async def moment(self, asleep: bool, call: bool) -> None:
        """Day Sense: asleep, or on a call."""
        self.asleep, self.on_call = asleep, call
        await self.night_tick()

    def night_now(self) -> bool:
        """The night look: inside the night hours, or asleep at home."""
        now = self.now()
        return (self.settings["herald"]["sleep"] and self.asleep and not self.phone_away
                or desk_settings.in_night(self.settings, now.hour, now.minute))

    def focus_until(self) -> float:
        """When the running work session ends (epoch seconds), 0 when none runs."""
        timer = self.timer
        if timer.focus and not timer.is_break and timer.state == "running":
            return float(round(time.time() + timer.remaining()))
        return 0.0

    def holds_notes(self) -> bool:
        """No phone cards now (incoming calls still show)."""
        herald = self.settings["herald"]
        return herald["hold"] and (self.asleep or self.on_call or herald["focus"] and self.focus_until() > 0)

    def focus_change(self) -> Optional[Tuple[float, bool]]:
        """(until, finished) when Herald should hear about focus, else None."""
        on = self.settings["herald"]["focus"]
        until = self.focus_until() if on else 0.0
        if until == self.focus_sent or (until and self.focus_sent and abs(until - self.focus_sent) <= FOCUS_DRIFT):
            return None
        self.focus_sent = until
        timer = self.timer
        return until, on and timer.state == "done" and timer.focus and not timer.is_break

    async def briefed(self) -> None:
        """Herald has read the full briefing: the Today list for a while."""
        if not (self.link.connected and self.settings["herald"]["brief"] and not self.busy()
                and not self.phone_away and not self.gallery.active and self.rows
                and self.controller.screen == "CLOCK" and self.music_back is None):
            return
        self.brief_until = self.mono() + BRIEF_SECONDS
        await self.controller.show_screen("TASKS")

    async def brief_tick(self) -> None:
        """Once a second: back to the clock when the Today list has had its time."""
        if self.brief_until is None or self.mono() < self.brief_until:
            return
        self.brief_until = None
        if self.controller.screen == "TASKS" and self.sel_id is None:
            await self.controller.show_screen("CLOCK")
        elif self.controller.screen in INFO_SCREENS and self.back_screen == "TASKS":
            self.back_screen = "CLOCK"

    async def quiet_button(self, toggle: Callable[[], bool]) -> None:
        """Keep Herald quiet for an hour, or end that, and say which."""
        try:
            quiet = await asyncio.to_thread(toggle)
        except Exception as e:
            log.warning("Keep quiet failed: %s", e)
            return
        # Never over a reminder or a call waiting for an answer.
        if self.card_up() and self.controller.card.tag != "quiet":
            return

        def close():
            return asyncio.sleep(0)

        await self._card_surface()
        await self.controller.show_card("Sage", "Quiet for an hour" if quiet else "Herald is back", "",
                                        {"OK": ("Close", close)}, seconds=QUIET_CARD_SECONDS,
                                        tag="quiet", auto_close=True)
