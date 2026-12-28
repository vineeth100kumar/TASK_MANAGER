"""Starting the desk clock from Sage's server (see db_server.py's startup)."""

import asyncio
import datetime
import logging
import re
from pathlib import Path
from typing import Callable, Optional

import notifier
from desk import settings as desk_settings
from desk.desk import Desk
from desk.link import LINK_FILE, ClockLink, load_token

log = logging.getLogger("desk")

BIND_RETRY = 5   # seconds between tries to open the clock's port

link: Optional[ClockLink] = None
desk: Optional[Desk] = None
_moment = (False, False)   # the last (asleep, call), which can come before the desk is up


async def run(now: Callable[[], datetime.datetime], events, phone) -> None:
    """events is Sage's EventHub (its listeners and broadcast), phone the
    phone_link.link that knows whether you're home and what's playing."""
    global link, desk
    link = ClockLink(load_token(), store=LINK_FILE)
    desk = Desk(link, now, phone, events.broadcast, settings=await asyncio.to_thread(desk_settings.load), morning_line=_radar_line)
    desk.asleep, desk.on_call = _moment
    events.listeners.append(desk.on_event)
    notifier.clock_reminder = desk.clock_reminder
    jobs = asyncio.create_task(desk.run())
    try:
        while True:
            try:
                await link.serve()
                break
            except OSError as e:
                # The port is still held (Sage restarting while the old one
                # lets go, or LUMO's old server): keep trying, so the clock
                # can always get back in.
                log.error("Desk clock link could not start: %s; trying again in %ss", e, BIND_RETRY)
                await asyncio.sleep(BIND_RETRY)
    finally:
        notifier.clock_reminder = None
        jobs.cancel()


def _radar_line():
    import radar
    if not radar.ENABLED:
        return None
    try:
        return radar.lumo_line()
    except Exception as e:  # the clock's tasks matter more than Radar's line
        log.warning("Radar line skipped: %s", e)
        return None


# The firmware in this checkout: what the clock could be running after a flash.
FIRMWARE_CONFIG = Path(__file__).resolve().parents[2] / "lumo" / "esp32_client" / "config.h"


def latest_firmware(path: Path = FIRMWARE_CONFIG) -> Optional[str]:
    try:
        match = re.search(r'#define\s+FW_VERSION\s+"([^"]+)"', path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return match.group(1) if match else None


def _version(text) -> tuple:
    try:
        return tuple(int(x) for x in str(text or "").split("."))
    except ValueError:
        return ()


def status(enabled: bool) -> dict:
    """What Sage's settings show about the clock. The token is only ever
    served behind Sage's key or login, like every other /api route."""
    from desk.link import PORT
    latest = latest_firmware()
    base = {"enabled": enabled, "port": PORT, "latestFirmware": latest}
    if link is None:
        return {**base, "connected": False, "token": load_token() if enabled else None, "updateAvailable": False, "state": None}
    running = link.fw
    return {
        **base, **link.status(), "token": link.token,
        "updateAvailable": bool(latest and running and _version(latest) > _version(running)),
        "state": desk.state() if desk is not None else None,
    }


async def save_settings(update: dict) -> dict:
    """Save a change from Sage's settings and apply it to a running clock.
    Raises ValueError, with a message for the person, if it doesn't check out."""
    saved = await asyncio.to_thread(desk_settings.save, update)
    if desk is not None:
        await desk.apply_settings(saved)
    return saved


async def reset_settings() -> dict:
    saved = await asyncio.to_thread(desk_settings.reset)
    if desk is not None:
        await desk.apply_settings(saved)
    return saved


async def depth_changed() -> None:
    """A new depth photo or setting from Sage: show it if the face is up."""
    if desk is not None:
        await desk.photo_changed()


def running() -> bool:
    return desk is not None


async def timer(action: str, seconds: int = 0, label: str = "") -> None:
    await desk.timer_do(action, seconds, label)


async def stopwatch(action: str) -> None:
    await desk.stopwatch_do(action)


async def ringing(action: str) -> bool:
    return await desk.ringing_do(action)


async def device(action: str, tone: str = "", volume: int = 0) -> bool:
    return await desk.device_do(action, tone, volume)


async def firmware(action: str, version: str = "", sha: str = "") -> str:
    """check: look on GitHub for a newer build now. install: send the newest
    build to the clock now (even after failures), or with `version` that
    build, older ones too. update: check, then install the newest. hold /
    release: stop automatic updates on what LUMO runs now, or let them go.
    Returns "" or why not."""
    if action == "install" and version:
        problem = await desk.ota.install(version, sha)
        if not problem:
            # Going back holds updates there (or they'd bring the newest straight
            # back); installing the newest lets them go again.
            newest = desk.ota.latest
            await desk.hold_firmware("" if newest and newest["version"] == version else version)
        await desk.announce()
        return problem
    if action == "hold":
        if not link or not link.fw:
            return "LUMO hasn't said which version it runs yet."
        await desk.hold_firmware(link.fw)
        return ""
    if action == "release":
        await desk.hold_firmware("")
        return ""
    if action == "check":
        await desk.ota.check()
        await desk.announce()
        return desk.ota.check_error
    if action == "install":
        return await desk.ota.start(force=True)
    if action == "update":
        problem = await desk.ota.update_now()
        if not problem:
            await desk.hold_firmware("")
        await desk.announce()
        return problem
    raise ValueError(f"Unknown firmware action {action!r}.")


async def press(button: str) -> bool:
    """Press one of the clock's buttons from Sage. False when the desk isn't running."""
    if desk is None:
        return False
    await desk.press(button)
    return True


# Hooks for db_server: Sage's voice, and the phone's older notifications.

async def moment(asleep: bool, call: bool) -> None:
    """speaker.py: whether Day Sense says asleep, or on a call, when either changes."""
    global _moment
    _moment = (asleep, call)
    if desk is not None:
        await desk.moment(asleep, call)


async def briefed() -> None:
    """speaker.py: the full briefing has just been read out."""
    if desk is not None:
        await desk.briefed()


async def voice(text: str) -> None:
    """speaker.py: the line it starts playing now, or "" when it has stopped."""
    if desk is not None:
        await desk.voice(text)


def wants_existing() -> bool:
    """phone_link asks: should the older notifications be read (just back home)?"""
    return desk is not None and desk.wants_missed()


def phone_note(entry: dict) -> None:
    if desk is not None:
        desk.phone_note(entry)


async def show_screen(screen: str) -> None:
    """Show one of the clock's screens now (from a voice command)."""
    if desk is None:
        raise ValueError("The desk clock isn't running.")
    if screen not in desk_settings.SCREENS:
        raise ValueError(f"Unknown screen {screen!r}.")
    await desk.controller.show_screen(screen)


async def set_lights(cmd: dict) -> dict:
    """Lights from a voice command: on or off, a mode, a brightness (0-100) or a
    step brighter or dimmer. Returns what to say."""
    if desk is None:
        return {"say": "The clock isn't running, sir.", "ok": False}
    if cmd.get("state") == "off":
        desk.lights_off = True
        desk.controller.lights = desk.lights()
        await desk.controller.send_lights()
        await desk.announce()
        return {"say": "Lights off"}
    update: dict = {}
    if cmd.get("mode"):
        update["mode"] = cmd["mode"]
    now = int(desk.settings["lights"]["brightness"])
    if cmd.get("brightness") is not None:
        update["brightness"] = max(0, min(100, int(cmd["brightness"])))
    elif cmd.get("delta") is not None:
        update["brightness"] = max(5, min(100, now + int(cmd["delta"])))
    if update:
        await save_settings({"lights": update})
    if desk.lights_off:
        desk.lights_off = False
        desk.controller.lights = desk.lights()
        await desk.controller.send_lights()
        await desk.announce()
    pct = int(desk.settings["lights"]["brightness"])
    if cmd.get("mode"):
        return {"say": f"Lights set to {cmd['mode'].lower()}"}
    if update:
        return {"say": f"Lights at {pct} percent"}
    return {"say": "Lights on"}
