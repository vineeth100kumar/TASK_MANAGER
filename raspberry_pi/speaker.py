"""
speaker.py - Sage's voice on the soundbar.

The soundbar is wired to a USB sound card on the Pi (the default output); a
Bluetooth soundbar still works if picked as the output in Settings > Bluetooth.
Then:

- Coming home: when the phone link sees you arrive (life_mode.ArrivalWatch,
  15+ minutes away), the Pi connects to the soundbar and greets you, in the
  manner of a devoted old-school English butler (at most once every
  GREET_EVERY_HOURS): the time, the weather, what's left today. Groq writes the line when
  there is a key; a plain template is the fallback, so it never stays silent.
- Reminders: while you're home, a reminder that fires is also spoken.
- Music: the Pi is a Spotify Connect speaker (spotify.py) that plays on the
  soundbar; Sage pauses it for a moment to speak.
- Phone audio (optional, off by default): with pass-through on, the Pi is a
  Bluetooth speaker for the phone (A2DP sink) and plays what it receives on
  the soundbar. It steps aside while Spotify plays. When the
  soundbar isn't connected, or pass-through is off, the Pi drops the phone's
  audio link so the phone's sound doesn't go to a Pi with nothing to play it.
- Quiet hours: nothing is said between quietStart and quietEnd, except the
  "Say hello now" test. "Keep quiet", sleep mode and the learned bedtime
  (herald_quiet.py) silence it the same way, at any time.
- Leaving: once you've been away leaveAfterMinutes, a soundbar the Pi
  connected is disconnected again, so the TV or another device can have it.

Audio goes to a USB sound card by default (the soundbar is wired to it), or to
a Bluetooth soundbar when that's picked as the output (Settings > Bluetooth >
Output). `aplay -D plughw:CARD=<card>,DEV=0` speaks on the USB card, `aplay -D
bluealsa:DEV=<soundbar>,PROFILE=a2dp` over Bluetooth; `bluealsa-aplay` passes
the phone's stream through. With Surround on, the sound goes through a small
LADSPA plugin (audio/sage_surround.c) on either output: the `sage_surround_usb`
ALSA device on the USB card, or `sage_surround` over bluez-alsa
(deploy/alsa/60-sage-surround.conf). It widens the stereo, adds early
reflections, lifts dialogue and bass, then hands the sound on. If it can't open,
Sage plays without it rather than staying silent. The voice is Kokoro, the same
one Reels use, run in a short-lived low-priority process (speak_worker.py) so
its ~300 MB goes away once a line is spoken.

Settings live in the metadata table under "speaker".
"""

import asyncio
import datetime
import hashlib
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional

import brain
import herald_quiet
from day_sense import day_sense
import day_rhythm
import brain_notice
import brain_worth
import herald_extras
import herald_journal
import plan_watch
import call_tasks
import item_actions
import sender_rank
try:
    import event_registry
except ImportError:
    event_registry = None


def _registry_herald(kind: str, text: str, queued: bool = False) -> None:
    if event_registry is None:
        return
    try:
        event_registry.event(
            f"herald.{kind}" if kind else "herald.say",
            text[:200],
            source="speaker",
            actor=("queued" if queued else "spoken"),
        )
    except Exception:
        pass

log = logging.getLogger("speaker")

DB_PATH = os.getenv("SAGE_DB_PATH", "sage_sync.db")
HERE = Path(__file__).resolve().parent
WORKER = HERE / "speak_worker.py"
SETTINGS_KEY = "speaker"
A2DP_SOURCE = "0000110a-0000-1000-8000-00805f9b34fb"   # the phone's side of "phone plays on the Pi"
DEVICE_IFACE = "org.bluez.Device1"
TRANSPORT_IFACE = "org.bluez.MediaTransport1"
CHECK_EVERY = 4.0
SPEAK_NICE = int(os.getenv("SAGE_SPEAK_NICE", "10"))
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
ADDRESS = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")

# Kokoro's voices that suit a butler; bm_george is the default (British, male).
VOICES = ["bm_george", "bm_lewis", "bm_daniel", "am_michael", "am_adam", "bf_emma", "bf_isabella", "af_heart", "af_bella"]

# The Pi is only the phone's notification companion; "be a speaker for my phone"
# is off unless SAGE_PHONE_SPEAKER=1 (and install_pi.sh was run with it too).
PHONE_SPEAKER_ALLOWED = os.getenv("SAGE_PHONE_SPEAKER", "0") == "1"

DEFAULTS: Dict[str, Any] = {
    "address": "",          # the soundbar; empty means the speaker is off
    "name": "",             # its name, for the UI
    "greet": True,          # say hello when you get home
    "leaveInstantly": True, # phone drops off Bluetooth = you've left at once (off = wait 5 minutes first)
    "goodbye": True,        # say a short goodbye when you leave
    "briefAfterHours": 2.5, # away at least this long = full task briefing; shorter = a short welcome back
    "reminders": True,      # speak reminders while you're home
    "phoneSpeaker": False,  # (was "passthrough", which defaulted on) be a Bluetooth speaker for the phone (laggier than Spotify; off by default)
    "chimes": True,         # short spoken lines when things happen (soundbar on, back home, Spotify picked)
    "witty": True,          # let Groq write the greeting (falls back to the template)
    "announceWhatsApp": True,  # Herald: "a message from X" for WhatsApp (never the text)
    "announceEmail": True,     # Herald: "an email from X" (never the subject or body)
    "announceMessages": True,  # Herald: "a message from X" for Instagram, Telegram, iMessage, etc.
    "planAware": True,         # Herald: spot a plan in a saved contact's message ("come at 5pm?") and offer a reminder; names, numbers and amounts are blanked before the AI sees it
    "callBackTasks": True,     # Herald: a missed call from someone you know becomes a "Call X back" task
    "announceRegularsOnly": False,  # Herald: only announce people who message you often (others wait for the recap)
    "announceBattery": True,   # Herald: phone battery is low (20% and below, once until it charges)
    "recap": True,             # Herald: after a trip, who messaged you while you were out and which reminders slipped by
    "headsUp": True,           # Herald: a word about rain, storm or snow as you head out
    "callHoldMinutes": 5,      # Herald: an answered call holds lines this long (the phone never says it ended)
    "callEtiquette": True,     # Herald: hold its own lines during a call, then say them as one line
    "windDown": "21:45",       # Herald: an evening line (closed today, first tomorrow) at this time; "" = off
    "lastWindDown": "",        # the day the evening line was last said; not user-set
    "birthday": "12-09",    # Herald: your birthday as MM-DD; that day the welcome and briefing wish you well ("" = off)
    "callMe": "",           # how the greeting addresses you ("" = no name, "sir" works)
    "voice": "bm_george",
    "speed": 1.0,
    "volume": 80,           # 10..100, applied to the speech itself
    "masterVolume": 100,    # 5..100, the sound card's own volume: everything the Pi plays (voice, Spotify, chimes)
    "quietStart": "22:30",
    "quietEnd": "07:00",
    "daySense": True,       # Herald: stay silent while Day Sense says you are asleep (no fixed hours)
    "learnBedtime": True,   # Herald: learn when you go to sleep and go soft (calls only) from 30 minutes before
    "leaveAfterMinutes": 20,  # 0 = never disconnect on leaving
    "lastGreetAt": 0,       # when the welcome-home greeting was last spoken (epoch s); not user-set
    "surround": "off",      # off | music | movie | wide (SURROUND below)
    "latency": "low",       # lowest | low | steady (LATENCY below): pass-through buffer
    "output": "auto",       # auto | usb | bluetooth: where the sound goes (auto = USB sound card when one is plugged in)
    "usbCard": "",          # ALSA card id to force ("" = first USB card that can play)
}

# How much the Pi buffers the phone's audio before the soundbar (bluealsa-aplay's
# PCM buffer and period, in microseconds). bluealsa-aplay's own default is
# 500 ms, which is most of the lag you hear; less buffer is less delay but can
# crackle if the Bluetooth link hiccups (Wi-Fi off on Ethernet helps).
LATENCY: Dict[str, Dict[str, int]] = {
    "lowest": {"buffer": 120000, "period": 30000},
    "low": {"buffer": 200000, "period": 50000},
    "steady": {"buffer": 500000, "period": 100000},
}

# Virtual surround presets: the sage_surround plugin's controls.
# width 0..1 widens the side above the bass, space 0..1 adds early reflections,
# dialog and bass are dB boosts (0..9) on the centre, air a 10 kHz shelf (dB),
# punch 0..1 a gentle compressor with make-up gain (fuller and louder).
SURROUND: Dict[str, Dict[str, float]] = {
    "music": {"width": 0.55, "space": 0.3, "dialog": 1, "bass": 4, "air": 3, "punch": 0.5},
    "movie": {"width": 0.7, "space": 0.55, "dialog": 5, "bass": 4, "air": 2, "punch": 0.6},
    "wide": {"width": 1.0, "space": 0.75, "dialog": 2, "bass": 3, "air": 3, "punch": 0.4},
}
SURROUND_PLUGIN = Path(os.getenv("SAGE_SURROUND_PLUGIN", "/usr/local/lib/sage/ladspa/sage_surround.so"))
SURROUND_CONF = Path(os.getenv("SAGE_SURROUND_CONF", "/etc/alsa/conf.d/60-sage-surround.conf"))


# --- Settings ---

def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
    return conn


def get_settings() -> dict:
    conn = _connect()
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    finally:
        conn.close()
    saved: Any = {}
    if row:
        try:
            saved = json.loads(row[0])
        except ValueError:
            saved = {}
    out = dict(DEFAULTS)
    if isinstance(saved, dict):
        out.update({k: v for k, v in saved.items() if k in DEFAULTS})
    if not PHONE_SPEAKER_ALLOWED:
        out["phoneSpeaker"] = False
    return out


def clean_settings(update: dict, current: Optional[dict] = None) -> dict:
    """Merge an update into the settings, refusing values that don't fit. Pure."""
    out = dict(current or DEFAULTS)
    for key in ("announceWhatsApp", "announceEmail", "announceMessages", "planAware", "announceBattery", "callBackTasks", "announceRegularsOnly", "recap", "callEtiquette", "headsUp", "greet", "goodbye", "leaveInstantly", "reminders", "phoneSpeaker", "witty", "chimes", "learnBedtime", "daySense"):
        if key in update:
            out[key] = bool(update[key])
    if not PHONE_SPEAKER_ALLOWED:
        out["phoneSpeaker"] = False
    if "address" in update:
        address = str(update.get("address") or "").strip().upper()
        if address and not ADDRESS.match(address):
            raise ValueError("That isn't a Bluetooth address.")
        out["address"] = address
        if not address:
            out["name"] = ""
    if "name" in update:
        out["name"] = str(update.get("name") or "")[:60]
    if "birthday" in update:
        bd = str(update.get("birthday") or "").strip()
        if bd and not re.fullmatch(r"(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", bd):
            raise ValueError("Birthday must look like 12-09 (month-day).")
        out["birthday"] = bd
    if "callMe" in update:
        out["callMe"] = re.sub(r"[^\w .'-]", "", str(update.get("callMe") or ""))[:30].strip()
    if "voice" in update:
        voice = str(update.get("voice") or "")
        if not re.fullmatch(r"[a-z]{2}_[a-z]+", voice):
            raise ValueError("Pick one of the voices.")
        out["voice"] = voice
    if "speed" in update:
        out["speed"] = round(max(0.7, min(1.4, float(update["speed"]))), 2)
    if "masterVolume" in update:
        out["masterVolume"] = int(max(5, min(100, int(update["masterVolume"]))))
    if "volume" in update:
        out["volume"] = int(max(10, min(100, int(update["volume"]))))
    for key in ("quietStart", "quietEnd"):
        if key in update:
            value = str(update.get(key) or "")
            if not HHMM.match(value):
                raise ValueError("Quiet hours need times like 22:30.")
            out[key] = value
    if "windDown" in update:
        value = str(update.get("windDown") or "")
        if value and not HHMM.match(value):
            raise ValueError("Wind-down needs a time like 21:45, or empty for off.")
        out["windDown"] = value
    if "callHoldMinutes" in update:
        out["callHoldMinutes"] = int(max(1, min(60, int(update["callHoldMinutes"]))))
    if "briefAfterHours" in update:
        out["briefAfterHours"] = round(max(0.25, min(24.0, float(update["briefAfterHours"]))), 2)
    if "leaveAfterMinutes" in update:
        out["leaveAfterMinutes"] = int(max(0, min(240, int(update["leaveAfterMinutes"]))))
    if "surround" in update:
        mode = str(update.get("surround") or "off")
        if mode != "off" and mode not in SURROUND:
            raise ValueError("Surround is off, music, movie or wide.")
        out["surround"] = mode
    if "output" in update:
        output = str(update.get("output") or "auto")
        if output not in ("auto", "usb", "bluetooth"):
            raise ValueError("Output is auto, usb or bluetooth.")
        out["output"] = output
    if "usbCard" in update:
        out["usbCard"] = re.sub(r"[^\w.-]", "", str(update.get("usbCard") or ""))[:40]
    if "latency" in update:
        latency = str(update.get("latency") or "")
        if latency not in LATENCY:
            raise ValueError("Delay is lowest, low or steady.")
        out["latency"] = latency
    return out


def _store_greet_time(at: float) -> None:
    settings = get_settings()
    settings["lastGreetAt"] = int(at)
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(settings)))
        conn.commit()
    finally:
        conn.close()


def _store_setting(key: str, value: Any) -> None:
    settings = get_settings()
    settings[key] = value
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(settings)))
        conn.commit()
    finally:
        conn.close()


def save_settings(update: dict) -> dict:
    settings = clean_settings(update, get_settings())
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(settings)))
        conn.commit()
    finally:
        conn.close()
    return settings


# --- Pure rules ---

def in_quiet(now: datetime.datetime, start: str, end: str) -> bool:
    """True inside quiet hours. A window like 22:30-07:00 runs over midnight;
    the same start and end means no quiet hours."""
    t = now.strftime("%H:%M")
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


WEATHER_WORDS = {"sun": "clear skies", "cloud": "cloudy", "rain": "rain about", "storm": "a storm about", "snow": "snow"}


def _clock(now: datetime.datetime) -> str:
    h = now.hour % 12 or 12
    return f"{h}:{now.minute:02d}" if now.minute else f"{h} o'clock"


def _number(n: int) -> str:
    words = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    return words[n] if 0 <= n < len(words) else str(n)


def greeting_facts(now: datetime.datetime, due: List[dict], overdue: List[dict], chill: bool,
                   weather: Optional[dict], habits_left: List[str], call_me: str) -> dict:
    """Everything the greeting may mention, as plain values. Hidden tasks never make it in."""
    def titles(items):
        return [str(i.get("title") or "").strip() for i in items if not i.get("isHidden") and str(i.get("title") or "").strip()]
    return {
        "partOfDay": part_of_day(now.hour),
        "time": _clock(now),
        "weekday": now.strftime("%A"),
        "name": call_me,
        "tempC": round(weather["temp_c"]) if weather and weather.get("temp_c") is not None else None,
        "sky": WEATHER_WORDS.get((weather or {}).get("icon", ""), ""),
        "dueToday": titles(due)[:5],
        "dueCount": len(titles(due)),
        "overdueCount": len(titles(overdue)),
        "habitsLeft": habits_left[:3],
        "chill": chill,
    }


def template_wake(f: dict) -> str:
    """The wake-up briefing without AI. Pure."""
    name = f", {f['name']}" if f.get("name") else ", sir"
    parts = ([f"Happy birthday{name}."] if f.get("birthday") else []) + [f"Good morning{name}. It's {f['time']} on {f['weekday']}."]
    if f.get("tempC") is not None:
        parts.append(f"{f['tempC']} degrees outside" + (f", {f['sky']}." if f.get("sky") else "."))
    n = f["dueCount"]
    if n == 0:
        parts.append("Nothing is asked of you today.")
    else:
        shown = f["dueToday"][:3]
        parts.append(f"You have {_number(n)} {'thing' if n == 1 else 'things'} today: " + ", ".join(shown) + ".")
    if f.get("overdueCount"):
        parts.append(f"{_number(f['overdueCount'])} overdue, when you're ready.")
    if f.get("habitsLeft"):
        parts.append(f"And don't forget {f['habitsLeft'][0]}.")
    return " ".join(parts)


def template_greeting(f: dict) -> str:
    """The greeting without AI: short, warm, and always something to say."""
    name = f", {f['name']}" if f.get("name") else ", sir"
    hello = "Welcome home" + name + "." if f["partOfDay"] == "night" else f"Good {f['partOfDay']}{name}. Welcome home."
    parts = ([f"Happy birthday{name}."] if f.get("birthday") else []) + [hello]
    weather = ""
    if f.get("tempC") is not None:
        weather = f" and {f['tempC']} degrees" + (f", {f['sky']}" if f.get("sky") else "")
    parts.append(f"It's {f['time']}{weather}.")
    n = f["dueCount"]
    if n == 0:
        parts.append("Nothing else is asked of you today.")
    else:
        first = f["dueToday"][0]
        parts.append(f"You have {_number(n)} {'thing' if n == 1 else 'things'} left today" + (f", starting with {first}." if n > 1 else f": {first}."))
    if f.get("overdueCount"):
        parts.append(f"And {_number(f['overdueCount'])} overdue, when you're ready.")
    if f.get("habitsLeft"):
        parts.append(f"Don't forget {f['habitsLeft'][0]}.")
    if f.get("memory"):
        parts.append(f["memory"])
    if f.get("chill"):
        parts.append("Work is put away for the evening." if f["partOfDay"] in ("evening", "night") else "Work is put away for now.")
    return " ".join(parts)


GREETING_PROMPT = """You are the voice of Sage, speaking as a devoted, old-school \
English butler in the manner of Alfred Pennyworth: unflappable, warm underneath, \
impeccably polite, with a dry, gently teasing wit and a quiet concern for the \
person's wellbeing (rest, food, not overworking). He is honest before he is nice: \
good news is stated plainly, bad news (overdue tasks, missed habits) just as plainly, with no \
flattery and no gushing. Write the one greeting spoken \
aloud on the soundbar as the person walks in the door.

Rules: at most 45 words. Plain spoken English only: no emojis, lists, quotes, \
markdown or stage directions. Use only the facts given; never invent tasks, \
weather or numbers. Mention the time, then the weather if given, then what is \
left today (name at most two items). One dry, affectionate aside at most, the \
kind a butler permits himself. Never mention Batman, Gotham or any film. \
Address them by the name given (as a butler would, e.g. "Master Vineeth" or \
"sir"), or as "sir" if there is none.

Facts (JSON):
"""


GREETING_PROMPT = GREETING_PROMPT.replace(
    "Facts (JSON):", 'If "memory" is given, you may work it in once, lightly, in your own words.\n\nFacts (JSON):')

WHATSAPP_APPS = {"net.whatsapp.WhatsApp", "net.whatsapp.WhatsAppSMB"}
EMAIL_APPS = {"com.apple.mobilemail", "com.google.Gmail", "com.microsoft.Office.Outlook",
              "com.readdle.smartemail", "ch.protonmail.protonmail", "com.yahoo.Aerogram"}
MESSAGING_APPS = {
    "com.burbn.instagram", "com.facebook.Messenger", "ph.telegra.Telegraph",
    "com.apple.MobileSMS", "com.tinyspeck.chatlyio", "com.microsoft.skype.teams",
    "com.toyopagroup.picaboo", "com.discord", "com.hammerandchisel.discord",
    "com.viber.app", "jp.naver.line.Phone", "org.thoughtcrime.securesms",
    "com.linkedin.LinkedIn",
}
IGNORED_APPS = {
    "in.swiggy.ios", "com.application.zomato", "com.ubercab.UberEats",
    "com.ubercab.UberClient", "net.dunzo.user", "com.blinkit.Blinkit",
    "com.bigbasket.mobileapp", "com.instamart.consumer",
    "com.amazon.Amazon", "com.flipkart.app", "in.amazon.mShop.android.shopping",
    "com.myntra.app", "com.meesho.supply",
    "com.phonepe.PhonePe", "net.one97.paytm", "com.google.android.apps.nbu.paisa.user",
    "com.bharatpe.app",
    "com.cleartrip.android", "com.makemytrip", "com.goibibo.app",
    "in.redbus.android", "com.olacabs.customer",
    "com.nykaa.app", "com.healthkart.app",
}
NOTICE_GAP_S = 300      # one announcement per sender per 5 min; the next message after that opens a fresh window (a reaction counts apart from a message)
_REACTION_RE = re.compile(r"^(reacted|liked|loved|laughed at|emphasized|disliked|questioned)\b", re.I)
DIGEST_S = 300          # ordinary messages wait and come as one line per 5 min; "important" ones still speak at once
NOTICE_GAP_STRANGER_S = 900   # someone who rarely writes: one announcement per 15 min
BATTERY_LOW = 20
BATTERY_CRITICAL = 10     # a second, firmer warning
BATTERY_DYING = 5         # a link lost at or below this is read as a dead phone, not as you leaving
BATTERY_RESET = 30
STATS_KEY = "senderStats"


def battery_next(level: int, warned: str) -> tuple:
    """(stage to announce or "", new warned stage). Stages: "", "low", "critical". Pure."""
    if level >= BATTERY_RESET:
        return "", ""
    if level <= BATTERY_CRITICAL and warned != "critical":
        return "critical", "critical"
    if level <= BATTERY_LOW and warned == "":
        return "low", "low"
    return "", warned


def away_delay(battery: Optional[int], leave_instantly: bool, quick: float, slow: float) -> float:
    """How long the phone may be off Bluetooth before you count as away. A nearly
    empty phone that drops off has most likely died, so give it the slow delay. Pure."""
    if leave_instantly and not (battery is not None and battery <= BATTERY_DYING):
        return quick
    return slow

_PHONE_NUMBER_RE = re.compile(r"^[\d\s\+\-\(\)]{7,}$")


def notice_kind(app_id: str) -> str:
    if app_id in WHATSAPP_APPS:
        return "whatsapp"
    if app_id in EMAIL_APPS:
        return "email"
    if app_id in MESSAGING_APPS:
        return "message"
    if app_id in IGNORED_APPS:
        return "ignored"
    return ""


# Notification wording is built on the Pi and never sent to Groq: names, numbers and
# bank senders stay in the house.
SELF_EMAIL_SENDERS = {"sage"}     # Sage's own mail: Sage already speaks its reminders itself
_BANK_RE = re.compile(r"\bbank\b|hdfc|icici|\bsbi\b|\baxis\b|kotak|instaalerts|\bupi\b", re.I)
_SMS_SENDER_ID_RE = re.compile(r"^[A-Z0-9]{4,}-[A-Z0-9]{1,2}$")   # DLT sender ids such as HDFCBK-T, TACBEL-P
_LINK_RE = re.compile(r"https?://\S+|www\.\S+|\(\s*[\w.-]+\.(?:com|in|me|be|link|app|io)\s*\)", re.I)
_BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")   # WhatsApp wraps titles in direction marks
CALL_KINDS = ("missedcall", "unknowncall", "unknowncallhidden", "call")   # let through a quiet / sleep when the same caller rings twice in 3 minutes
MESSAGE_KINDS = ("whatsapp", "message", "reel", "video", "location", "link")   # a message, however it is worded
_DIGIT_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def _plan_ask(system: str, user: str) -> str:
    """The AI for plan drafts: Groq only, the same key Chat capture uses. It is given blanked text."""
    import chat_capture
    return chat_capture._ask_groq(system, user)


def link_kind(text: str) -> str:
    """"reel", "video", "location", "link", or "" when the text holds no link. Names the kind only. Pure."""
    m = _LINK_RE.search(text or "")
    if not m:
        return ""
    host = m.group(0).lower()
    if any(k in host for k in ("instagram", "facebook", "fb.watch", "fb.me")):
        return "reel"
    if any(k in host for k in ("youtube", "youtu.be")):
        return "video"
    if any(k in host for k in ("maps.", "goo.gl/maps", "maps.app")):
        return "location"
    return "link"


def is_bank_sender(kind: str, sender: str) -> bool:
    """A bank's SMS, WhatsApp or email: spoken as "a bank alert", never by name. Pure."""
    return kind in ("whatsapp", "message", "email") and bool(_BANK_RE.search(sender or ""))


_BUSINESS_TEXT_RE = re.compile(r"^message:|\b(offer|sale|discount|% ?off|cashback|coupon|use code|shop now|order now|t&c|free delivery)\b", re.I)


def is_sms_sender_id(app_id: str, sender: str, text: str = "") -> bool:
    """A business text: a header like TACBEL-P, a brand's business message ("Message: ..."), or
    plain promo wording. Silent unless it is a bank. Pure."""
    if app_id != "com.apple.MobileSMS":
        return False
    return bool(_SMS_SENDER_ID_RE.match(sender or "") or _BUSINESS_TEXT_RE.search((text or "").strip()))


def spoken_digits(number: str, last: int = 5) -> str:
    """The last few digits of a number, one by one in words, so it is never read as a quantity. Pure."""
    digits = [c for c in (number or "") if c.isdigit()][-last:]
    return ", ".join(_DIGIT_WORDS[int(c)] for c in digits)


_NOTICE_LINES = {
    "whatsapp": [
        "Pardon the interruption{name}. You have a WhatsApp message from {who}.",
        "A WhatsApp message from {who}{name}. Whenever you're ready.",
        "If I may{name}, {who} has sent you a message on WhatsApp.",
        "{who} is on WhatsApp{name}, with a message for you.",
        "A word from {who} on WhatsApp{name}. No rush.",
    ],
    "email": [
        "Pardon the interruption{name}. You have an email from {who}.",
        "An email from {who} has just arrived{name}. At your convenience.",
        "If I may{name}, there's an email from {who} awaiting your attention.",
        "{who} has written to you{name}. It is in your inbox.",
        "Mail from {who}{name}, whenever it suits.",
    ],
    "message": [
        "Pardon the interruption{name}. You have a message from {who}.",
        "A message from {who}{name}. Whenever you're ready.",
        "If I may{name}, {who} has sent you a message.",
        "{who} has written to you{name}. No rush.",
        "A message from {who}{name}, when you have a moment.",
    ],
    "reel": [
        "{who} sent you a reel{name}.",
        "A reel from {who}{name}, whenever you're ready.",
        "If I may{name}, {who} has shared a reel with you.",
    ],
    "video": [
        "{who} sent you a video{name}.",
        "A video from {who}{name}, whenever you're ready.",
        "If I may{name}, {who} has shared a video with you.",
    ],
    "location": [
        "{who} shared a location with you{name}.",
        "A location from {who}{name}.",
        "If I may{name}, {who} has sent you a place on the map.",
    ],
    "link": [
        "{who} sent you a link{name}.",
        "A link from {who}{name}, whenever you're ready.",
        "If I may{name}, {who} has shared a link with you.",
    ],
    "bank": [
        "A bank alert has arrived{name}.",
        "Pardon the interruption{name}. There is a bank alert.",
        "If I may{name}, your bank has sent an alert.",
    ],
    "unknowncall": [
        "An unknown number is calling{name}, ending {who}.",
        "Pardon me{name}, a number I don't know is ringing, ending {who}.",
        "Someone unsaved is calling{name}. The number ends {who}.",
    ],
    "unknowncallhidden": [
        "An unknown caller is ringing{name}.",
        "Pardon me{name}, someone with no number is calling.",
    ],
    "reaction": [
        "A small reaction from {who}{name}, to one of your messages.",
        "{who} has reacted to your message{name}. Nothing urgent.",
        "If I may{name}, {who} reacted to something you sent.",
    ],
    "missedcall": [
        "You missed a call from {who}{name}. I've put a call back on your list.",
        "{who} rang while you were away{name}. Calling back is on your list.",
        "If I may{name}, {who} called and I've added a call back to your tasks.",
    ],
    "batterycritical": [
        "Pardon me{name}, your phone is nearly out of battery. I'd plug it in at once.",
    ],
    "battery": [
        "Pardon me{name}, your phone is running low on battery. Perhaps a charger is in order.",
    ],
}
_notice_idx: dict[str, int] = {}
_BRAIN_NOTICE_KINDS = ("whatsapp", "email", "message")


def digest_line(senders: List[str], count: int, call_me: str = "") -> str:
    """One line for several waiting messages: who and how many, never what."""
    name = f", {call_me}" if call_me else ""
    shown = senders[:3]
    more = len(senders) - len(shown)
    if more:
        who = ", ".join(shown) + f" and {more} other{'s' if more > 1 else ''}"
    else:
        who = ", ".join(shown[:-1]) + " and " + shown[-1] if len(shown) > 1 else shown[0]
    return f"{count} messages waiting{name}, from {who}."


def notice_line(kind: str, sender: str, call_me: str = "") -> str:
    """Hardcoded Alfred/Jarvis phrases that cycle. Only who, never what."""
    who = sender or "someone"
    name = f", {call_me}" if call_me else ""
    lines = _NOTICE_LINES.get(kind, _NOTICE_LINES["message"])
    idx = _notice_idx.get(kind, 0) % len(lines)
    _notice_idx[kind] = idx + 1
    return lines[idx].format(who=who, name=name)


HONEST_PERSONA = """You are the voice of Sage, the AI that runs the person's home, in the manner of \
Alfred Pennyworth and Tony Stark's Jarvis: a loyal, unflappable butler-AI who is honest before he is nice. \
You report how things really stand. When things are good you say so, briefly and plainly. When they are \
not (tasks overdue, habits missed, nothing done) you say that just as plainly: dry, matter-of-fact, \
never cruel, never scolding. You do not flatter and you do not praise by default: a genuinely good \
state earns one understated word of approval, an ordinary state earns none, a bad state earns the \
honest observation. No cheerleading, no exclamation marks, no gushing words (amazing, wonderful, \
fantastic, delighted). Dry wit is rare and never forced. Never repeat a stock phrase: say it fresh. """

_SPOKEN_RULES = """Plain spoken English only: no emojis, lists, quotes, markdown or stage directions. \
Address them by the name given (e.g. "Master Vineeth"), or "sir" if none. Never mention Batman, \
Gotham or any film."""

CONTENT_READY_PROMPT = HONEST_PERSONA + """Write ONE short line (at most 22 words) spoken aloud to say that a scheduled \
post or reel has finished drawing and is ready to look at. Facts: "kind" (post or reel), "title", \
"project" (may be empty), "when" (when it is due to go live, such as Monday at 9 AM; may be empty), and \
"late" (true if that time has already passed: then say so plainly). Say it is ready. Mention the title \
at most once, do not praise the work, and do not read anything but the title and the time. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

POST_DUE_PROMPT = HONEST_PERSONA + """Write ONE short line (at most 22 words) spoken aloud to tell the person it is time to \
post something that is finished and ready. Facts: "kind" (post or reel), "title", "project" (may be empty), \
"when" (when it was due, such as Monday at 9 AM; may be empty), and "stillWaiting" (true if this is the \
reminder the next morning, because it was not posted yet: say so plainly, without scolding). Mention the \
title at most once and do not praise the work. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

BACK_ONLINE_PROMPT = HONEST_PERSONA + """Write ONE short line (at most 14 words) spoken aloud to say that \
Sage is back online. "reason" says why it was down: update (restarted with the latest changes), \
restart, reboot, power (a power cut or blip) or crash (it fell over). Be honest about the reason: \
if it crashed or lost power, say so plainly without drama; do not dress a crash up as an update. \
Do not mention clock times or durations. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

WHATS_NEW_PROMPT = HONEST_PERSONA + """Write a short spoken line (at most 40 words) telling the person what is new \
now that Sage restarted with an update. "changes" are the developer's commit titles, newest first. Pick \
the two or three that matter most to the person, say each as a plain thing you can now do or that works \
better, like a robot reporting its own upgrades ("I can now...", "I have learned to..."). Skip \
internal fixes nobody would notice. Do not read commit titles word for word and do not mention commits, \
code, or versions. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

RECAP_PROMPT = HONEST_PERSONA + """Write a short spoken line (at most 40 words) telling the person what \
they missed. The facts list who messaged, emailed or tried to ring them (use each name exactly as \
given, include every one, say nothing about what any message said, you do not know) and which \
timed reminders slipped past (read each title as given). "setting" says whether they were out ("while \
you were out") or on a call. Matter-of-fact; if a reminder slipped, say so without sugar. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

WIND_PROMPT = HONEST_PERSONA + """Write the short evening line (at most 40 words) spoken aloud as the \
day winds down. "closed" is how many tasks they finished today, "overdue" how many are overdue, \
"first" is what comes first tomorrow (say it as given, or say tomorrow is clear if null), \
"memory" is an optional pattern worth one light remark. Judge the day honestly from the numbers: \
several things closed with nothing overdue is a good day and you may say so in a few words; nothing \
closed, or things overdue, is a poor one and you say that plainly, once, without a lecture. \
You may say counts in words. End by wishing them rest only if it fits naturally. """ + _SPOKEN_RULES + """

Facts (JSON):
"""

HEADSUP_PROMPT = HONEST_PERSONA + """Write ONE short line (at most 16 words) spoken as the person heads \
out, warning them about the weather in "sky" (rain, storm or snow) and what to take or do about it. \
""" + _SPOKEN_RULES + """

Facts (JSON):
"""

COMMAND_PROMPT = """You are the voice of Sage, the AI that runs the person's home, speaking as \
Alfred Pennyworth crossed with Tony Stark's Jarvis: a devoted, unflappable butler-AI, warm, \
dry and gently witty. The person just gave a spoken command and it has been carried out. \
Write ONE short line (at most 18 words) spoken aloud to confirm it, in your own words. \
State exactly what was done using the times and lengths given in "what", unchanged (say \
"6:30" as 6:30, never round or invent a time). Plain spoken English only: no emojis, quotes, \
lists or stage directions. Address them by the name given, or "sir" if none.

Facts (JSON):
"""

_COMMAND_LINES = [
    "Very good{name}. {What}.",
    "Consider it done{name}. {What}.",
    "Right away{name}. {What}, as you wish.",
    "Of course{name}. {What}.",
]
_command_idx = [0]


def command_line(what: str, call_me: str = "") -> str:
    """A curated Alfred/Jarvis confirmation, used when Groq is unavailable."""
    what = " ".join((what or "Done").split()).rstrip(".")
    name = f", {call_me}" if call_me else ""
    line = _COMMAND_LINES[_command_idx[0] % len(_COMMAND_LINES)]
    _command_idx[0] += 1
    return line.format(name=name, What=what[:1].upper() + what[1:])


def command_line_ok(line: str, what: str) -> bool:
    """A Groq confirmation must keep every number of what was done."""
    return all(n in line for n in re.findall(r"\d+", what or ""))


_STANDING_RULES = """"standing" says how things really stand: verdict is good (plenty closed, nothing \
overdue), fine (nothing overdue), slipping (a task or two overdue) or behind (several overdue), with \
the counts overdue, dueToday, closedToday and habitsLeft. Let the verdict set the tone. good: one \
understated word of approval at most. fine: plain, no praise. slipping: say, dryly, that something \
is overdue. behind: say plainly that the list is getting ahead of them, no scolding. You may give a \
count in words (never digits), or say "a few". Do not list task titles. Every line must sound new: \
never reuse the wording, opening or joke of any line listed under "avoid". Never state a clock time \
or a date: the line is spoken a minute or two after it is written, so keep it timeless. If "memory" is \
given you may allude to it once, lightly, in words. A plain greeting for the part of day given is fine; \
never say "now", "just now" or an hour. 12 to 28 words, one or two sentences. """

DAILY_PROMPTS = {
    "welcome": HONEST_PERSONA + """Write the short line spoken aloud when the person comes back home: \
a plain welcome for the part of day, nothing more. If "trip" is given, let the words fit it \
without stating any time: "quick" a short errand, "long" a long absence, "again" yet another return \
today (then keep it to 4 words). NEVER give a progress report: no counts of tasks \
closed, due or overdue, no habits, no verdict on how the day went (the full briefing does that, not you). \
At most a few dry words of character, and "memory" may be alluded to once, lightly, in words. Never state \
a clock time or a date. Every line must sound new: never reuse the wording, opening or joke of any line \
listed under "avoid". 6 to 16 words, one sentence. """ + _SPOKEN_RULES + """

Facts (JSON):
""",
    "goodbye": HONEST_PERSONA + """Write the very short line spoken aloud as the person heads out of the house: \
a brief send-off only, at most 8 words. NEVER mention progress, tasks, habits, counts, overdue items, \
the day's results or anything pending: they are leaving, not reporting. Never state a clock time or a \
date. Every line must sound new: never reuse the wording or opening of any line listed under "avoid". \
""" + _SPOKEN_RULES + """

Facts (JSON):
""",
}


WAKE_PROMPT = GREETING_PROMPT.replace(
    "Write the one greeting spoken aloud on the soundbar as the person walks in the door.",
    "Write the good-morning briefing spoken aloud on the soundbar just after the person switched off their wake-up alarm.",
).replace("at most 45 words", "at most 70 words").replace(
    "(name at most two items)", "(name at most three items, and the overdue count if any)")

READY_MAX_AGE_S = 3 * 3600    # (no longer used: a made line is kept until something it depends on changes)
BRIEF_MIN_GAP_S = 300         # the briefing is rebuilt at most this often, however often your tasks change
WEATHER_EVERY_S = 600         # how often the weather is looked at
WEATHER_STEP_C = 1.0          # the weather counts as changed from this many degrees, or a new sky
CALL_EXEMPT_KINDS = ("command", "replay", "test")   # you asked for it, the call's own recap, a test: these speak during a call; every other line waits
CALL_HOLD_S = 5 * 60                            # default; the "callHoldMinutes" setting wins. An answered call holds lines at most this long (the phone never says it ended)
RECAP_WAIT_S = 25                               # after you're back, how long the phone gets to hand over what you missed
LATE_SAID_KEY = "heraldLateSaid"   # when the late-returns remark was last made (epoch s): once a week at most
MEMORY_EVERY_S = 6 * 3600     # a memory remark is offered to a welcome/goodbye at most this often
FLAP_S = 240.0                # a goodbye right after a welcome (or the reverse) is a flapping link, not you
WIND_QUIET_S = 2 * 3600       # no evening wind-down this soon after a welcome, briefing or recap: it would repeat the progress report
HERALD_GAP_S = float(os.getenv("SAGE_HERALD_GAP", "45"))   # a welcome or a goodbye is not repeated sooner than this

# One short line spoken when Sage comes back after being down. Reasons come
# from uptime.py (update, restart, reboot, power cut, crash).
BACK_ONLINE_LINES = {
    "update": "Back online, with the latest changes.",
    "restart": "Back online.",
    "reboot": "Back online after a reboot.",
    "power": "Back online after a power blip.",
    "crash": "Back online after a hiccup.",
}


def _whats_new_fallback(changes: List[str]) -> str:
    """No-AI line: the first couple of titles, trimmed."""
    items = [c.split(":", 1)[-1].strip().rstrip(".") for c in changes[:2]]
    items = [i[:70] for i in items if i]
    if not items:
        return ""
    return "New since last time: " + "; ".join(items) + "."


def _update_changes(outage: dict) -> List[str]:
    """Commit titles the update brought in; empty if nothing changed."""
    try:
        import system_health
        import uptime
        old = (outage or {}).get("fromCommit")
        new = system_health.COMMIT
        if not old or not new or old == new:
            return []
        return uptime.changes(old, new, 8)
    except Exception as e:
        log.info("What's-new lookup failed: %s", e)
        return []


def _back_online_kind(outage: dict) -> str:
    """The most telling reason among an outage's restarts. Mirrors
    uptime._main_reason so the spoken line matches the back-up email."""
    reasons = (outage or {}).get("reasons") or []
    kinds = [r.get("kind") for r in reasons]
    for kind in ("power", "crash", "update", "reboot", "restart"):
        if kind in kinds:
            return kind
    return "restart"
GREET_EVERY_HOURS = float(os.getenv("SAGE_GREET_EVERY_HOURS", "6"))


# Short, quiet lines for things that happen around the house. One is picked at
# random so it doesn't sound canned; each kind waits its cooldown before it is
# said again, and a line that can't be said within EVENT_STALE_S is dropped.
EVENT_LINES: Dict[str, List[str]] = {
    "soundbar": ["Sound's on.", "Speaker's ready.", "Connected.", "All set."],
    "home": ["Welcome back{name}.", "Good to have you back{name}.", "Welcome back."],
    "spotify": ["Spotify's here.", "Playing here.", "Over to Spotify."],
}
EVENT_COOLDOWN_S: Dict[str, float] = {"soundbar": 600, "home": 1800, "spotify": 900}
EVENT_STALE_S = 20.0


def event_line(kind: str, call_me: str = "", pick: Callable[[List[str]], str] = random.choice) -> str:
    """The line for an event, or "" for an unknown one. Pure apart from `pick`."""
    lines = EVENT_LINES.get(kind)
    if not lines:
        return ""
    return pick(lines).replace("{name}", f", {call_me}" if call_me else "")


def event_due(kind: str, last: Dict[str, float], now: float) -> bool:
    """Has this kind of line waited out its cooldown? Pure."""
    return now - last.get(kind, 0.0) >= EVENT_COOLDOWN_S.get(kind, 600)


def trip_bucket(away_s: float, trips_today: int = 1) -> str:
    """How the trip you just came back from feels: "quick" (under 40 min), "long" (6 h or more), "again"
    (the third trip or more today), else "" (an ordinary trip: today's made-ahead welcome fits). Pure."""
    if trips_today >= 3:
        return "again"
    if away_s <= 0:
        return ""
    return "quick" if away_s < 40 * 60 else "long" if away_s >= 6 * 3600 else ""


def greet_due(last_at: float, now: float, hours: float = GREET_EVERY_HOURS) -> bool:
    """One welcome-home greeting per `hours`. Pure."""
    return not last_at or now - last_at >= hours * 3600


DAILY_LINES: Dict[str, List[str]] = {
    "welcome": [
        "Welcome back{name}. I kept the house exactly as you left it. Mostly.",
        "Ah, you're back{name}. The place felt rather quiet without you.",
        "Welcome home{name}. Everything is in order, and I have been entirely well behaved.",
        "Good to see you again{name}. I took the liberty of keeping everything warm.",
        "There you are{name}. I was beginning to talk to the furniture.",
        "Welcome back{name}. All systems are humming, and so, I confess, am I.",
        "Back so soon{name}? Splendid. The house is yours.",
    ],
    "goodbye": [
        "Off you go{name}. I shall mind the house, and not touch a thing.",
        "Safe travels{name}. I'll keep the lights on, figuratively speaking.",
        "Goodbye for now{name}. Do try to come back in one piece.",
        "Until later{name}. I shall be here, being quietly magnificent.",
        "Take care out there{name}. The house is in excellent hands. Mine.",
        "Leaving already{name}? Very well. I'll keep an eye on everything.",
        "Mind how you go{name}. I'll have everything ready for your return.",
    ],
}


def herald_extras_later(hhmm: str, minutes: int = 90) -> str:
    """The clock time `minutes` after hhmm, capped at 23:59, so an evening line is only said in its window. Pure."""
    h, m = int(hhmm[:2]), int(hhmm[3:])
    total = min(h * 60 + m + minutes, 23 * 60 + 59)
    return f"{total // 60:02d}:{total % 60:02d}"


def brief_due(away_s: float, last_at: float, now: float, hours: float) -> bool:
    """Full task briefing only after a long absence (`away_s` known), else
    fall back to `hours` since the last briefing. Pure."""
    if away_s > 0:
        return away_s >= hours * 3600
    return not last_at or now - last_at >= hours * 3600


def is_birthday(settings: dict, now: datetime.datetime) -> bool:
    """Is today the birthday kept in the settings (MM-DD)? Pure."""
    return bool(settings.get("birthday")) and now.strftime("%m-%d") == settings["birthday"]


BIRTHDAY_RULE = """

TODAY IS THEIR BIRTHDAY ("birthday" is true in the facts). Open with a birthday wish in your own dry, \
warm-underneath Alfred voice: one short, sincere sentence, no exclamation marks, no age, no gushing. \
Then carry on as instructed below. Do not drop the wish."""


def with_birthday(prompt: str) -> str:
    """The prompt with the birthday rule placed just before its facts. Pure."""
    marker = "Facts (JSON):"
    return prompt.replace(marker, BIRTHDAY_RULE.strip() + "\n\n" + marker, 1) if marker in prompt else prompt + BIRTHDAY_RULE


def settings_fp(settings: dict) -> str:
    """What about the settings changes how a made line sounds. Pure."""
    keep = [settings.get(k) for k in ("voice", "speed", "volume", "callMe", "witty")]
    keep.append(is_birthday(settings, datetime.datetime.now()))   # a line made yesterday evening has no wish in it
    return hashlib.sha1(json.dumps(keep, default=str).encode()).hexdigest()[:8]


def weather_changed(made: Optional[dict], now: Optional[dict], step: float = WEATHER_STEP_C) -> bool:
    """Has the weather moved enough to say something new? A degree or more, or a different sky.
    Not being able to see the weather now is no change. Pure."""
    if not now:
        return False
    if not made:
        return True
    if (made.get("icon") or "") != (now.get("icon") or ""):
        return True
    try:
        return abs(float(now["temp_c"]) - float(made["temp_c"])) >= step
    except (KeyError, TypeError, ValueError):
        return False


def briefing_key(facts: dict, day: str) -> str:
    """Identifies today's briefing by what it says about your tasks. Time of day and weather are left out, so they don't force a new one. Pure."""
    keep = {k: facts.get(k) for k in ("name", "dueToday", "dueCount", "overdueCount", "habitsLeft", "chill", "memory")}   # memory: a daytime late remark must not be replayed at night
    return hashlib.sha1(json.dumps([day, keep], sort_keys=True).encode()).hexdigest()[:12]


def daily_line(kind: str, day: str, call_me: str = "") -> str:
    """Today's welcome-back or goodbye line: one pick per day, stable all day. Pure."""
    lines = DAILY_LINES.get(kind) or []
    if not lines:
        return ""
    pick = lines[int(hashlib.sha1(f"{kind}{day}".encode()).hexdigest(), 16) % len(lines)]
    return pick.replace("{name}", f", {call_me}" if call_me else "")


BIRTHDAY_LINES = [
    "Happy birthday{name}. The house is in order, and I took the liberty of not mentioning your age.",
    "Many happy returns{name}. Another year older, and still the only one I take orders from.",
    "Happy birthday{name}. Welcome home. Do try to leave the list alone today.",
]


def fresh_fallback(kind: str, call_me: str = "", recent: Optional[List[str]] = None, pick: Callable[[List[str]], str] = random.choice,
                   birthday: bool = False) -> str:
    """A curated welcome/goodbye line that wasn't said lately. Pure apart from `pick`."""
    lines = BIRTHDAY_LINES if birthday and kind == "welcome" else DAILY_LINES.get(kind) or []
    lines = [l.replace("{name}", f", {call_me}" if call_me else "") for l in lines]
    fresh = [l for l in lines if l not in (recent or [])] or lines
    return pick(fresh) if fresh else ""


def standing_facts(overdue: int, due_today: int, closed_today: int, habits_left: int) -> dict:
    """How things honestly stand, so Herald can say good when good and bad when bad. Pure."""
    if overdue >= 3:
        verdict = "behind"
    elif overdue >= 1:
        verdict = "slipping"
    elif closed_today >= 3:
        verdict = "good"
    else:
        verdict = "fine"
    return {"verdict": verdict, "overdue": overdue, "dueToday": due_today,
            "closedToday": closed_today, "habitsLeft": habits_left}


def names_ok(line: str, names: List[str]) -> bool:
    """A written line must say every name it was given (first word, any case). Pure."""
    low = (line or "").lower()
    return all((n.split() or [""])[0].lower() in low for n in names if n)


def chime_for(kind: str) -> str:
    """The chime is only for you coming in or going out: "up" for a welcome (and the
    briefing that follows a long absence), "down" for a goodbye. Every other line
    (notices, reminders, voice-command replies, event lines) is spoken without one."""
    if kind == "goodbye":
        return "down"
    if kind in ("welcome", "greeting"):
        return "up"
    return ""


def speech_cache_dir() -> Path:
    return Path(os.getenv("SAGE_SPEECH_CACHE") or (Path(DB_PATH).resolve().parent / "speech-cache"))


def speech_cache_path(kind: str, day: str, text: str, settings: dict) -> Path:
    """Where today's line is kept; the name changes with the words or the voice, so a changed setting re-renders. Pure."""
    key = hashlib.sha1(f"{text}|{settings['voice']}|{settings['speed']}|{settings['volume']}|chime4".encode()).hexdigest()[:10]
    return speech_cache_dir() / f"{day}-{kind}-{key}.wav"


def cache_ok(path: Path) -> bool:
    """A cached wav is usable when it exists, has a RIFF header and some audio."""
    try:
        if path.stat().st_size < 4000:
            return False
        with open(path, "rb") as f:
            return f.read(4) == b"RIFF"
    except OSError:
        return False


def clean_line(text: str, limit: int = 420) -> str:
    """An AI answer made safe to speak: one paragraph, no markup, no quotes around it."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    t = re.sub(r"[*_#`>\[\]]", "", t)
    t = re.sub(r"\s+", " ", t).strip().strip('"“”\' ')
    if len(t) > limit:
        cut = t[:limit]
        t = cut[:cut.rfind(".") + 1] if "." in cut else cut
    return t


def reminder_line(message: dict) -> str:
    title = str(message.get("title") or "").strip()
    body = str(message.get("body") or "").strip()
    line = f"Pardon the interruption. A reminder: {title}."
    if body and body.lower() not in ("reminder", title.lower()) and len(body) < 120:
        line += f" {body.rstrip('.')}."
    return line


def audio_links(objects: dict, soundbar: str, phone: str) -> dict:
    """Which audio links are up, from BlueZ's GetManagedObjects. Pure.
    A MediaTransport1 under a device's path is an A2DP stream with it."""
    paths: Dict[str, dict] = {}
    for path, ifaces in objects.items():
        dev = ifaces.get(DEVICE_IFACE)
        if dev and "Address" in dev:
            addr = str(_val(dev.get("Address"))).upper()
            paths[addr] = {"path": path, "connected": bool(_val(dev.get("Connected"))), "paired": bool(_val(dev.get("Paired"))),
                           "name": _val(dev.get("Alias")) or _val(dev.get("Name")) or addr}
    transports = [p for p, ifaces in objects.items() if TRANSPORT_IFACE in ifaces]

    def streaming(addr: str) -> bool:
        d = paths.get((addr or "").upper())
        return bool(d) and any(t.startswith(d["path"] + "/") for t in transports)

    sb = paths.get((soundbar or "").upper())
    return {
        "soundbar": {
            "known": bool(sb), "paired": bool(sb and sb["paired"]), "connected": bool(sb and sb["connected"]),
            "audio": streaming(soundbar), "name": sb["name"] if sb else "",
        },
        "phoneAudio": bool(phone) and streaming(phone),
    }


def _val(v: Any) -> Any:
    return getattr(v, "value", v)


def _surround_args(preset: dict) -> str:
    return (f"WIDTH={preset['width']:g},SPACE={preset['space']:g},"
            f"DIALOG={preset['dialog']:g},BASS={preset['bass']:g},AIR={preset['air']:g},PUNCH={preset['punch']:g}")


def output_device(address: str, surround: str, ready: bool) -> str:
    """The ALSA device for a Bluetooth soundbar, through surround when it's on
    and installed. Pure."""
    preset = SURROUND.get(surround) if ready else None
    if not preset:
        return f"bluealsa:DEV={address},PROFILE=a2dp"
    return f"sage_surround:DEV={address},{_surround_args(preset)}"


def usb_output_device(card_id: str, surround: str, ready: bool) -> str:
    """The ALSA device for a USB sound card, through surround when it's on and
    installed (sage_surround_usb, from 60-sage-surround.conf). Pure."""
    preset = SURROUND.get(surround) if ready else None
    if not preset:
        return f"plughw:CARD={card_id},DEV=0"
    return f"sage_surround_usb:CARD={card_id},{_surround_args(preset)}"


def passthrough_cmd(device: str, phone: str, latency: str) -> List[str]:
    """bluealsa-aplay with the chosen buffer. Pure."""
    lat = LATENCY.get(latency, LATENCY["low"])
    return ["bluealsa-aplay", "--profile-a2dp", f"--pcm-buffer-time={lat['buffer']}",
            f"--pcm-period-time={lat['period']}", "-D", device, phone]


def parse_cards(text: str, playback: Callable[[str], bool]) -> List[dict]:
    """Sound cards from /proc/asound/cards. A card line looks like
    ` 1 [Device         ]: USB-Audio - USB Audio Device`. Pure."""
    cards = []
    for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(\S+)\s+-\s+(.+)$", text, re.M):
        num, cid, driver, name = m.groups()
        cards.append({"num": int(num), "id": cid, "usb": driver.lower().startswith("usb"),
                      "name": name.strip(), "playback": playback(num)})
    return cards


def usb_cards() -> List[dict]:
    try:
        text = Path("/proc/asound/cards").read_text()
    except OSError:
        return []
    return parse_cards(text, lambda n: Path(f"/proc/asound/card{n}/pcm0p").exists())


def usb_card(preferred: str = "") -> Optional[dict]:
    """The USB sound card to play on: the one asked for, else the first that can play."""
    cards = [c for c in usb_cards() if c["usb"] and c["playback"]]
    for c in cards:
        if preferred and c["id"] == preferred:
            return c
    return cards[0] if cards else None


def uses_usb(settings: dict) -> bool:
    """True when sound goes to a USB card: asked for, or auto with one plugged in."""
    if settings.get("output") == "bluetooth":
        return False
    return usb_card(settings.get("usbCard", "")) is not None


def has_output(settings: dict) -> bool:
    """Somewhere to play: a USB card, or a picked Bluetooth soundbar."""
    return bool(settings.get("address")) or uses_usb(settings)


MIXER_PREFER = ("Master", "PCM", "Speaker", "Headphone", "Headset", "Line Out")


def pick_mixer_control(scontrols: str) -> str:
    """Which of `amixer scontrols` to move for the card's output volume. Pure."""
    names = re.findall(r"Simple mixer control '([^']+)'", scontrols)
    for want in MIXER_PREFER:
        for n in names:
            if n.lower() == want.lower():
                return n
    return names[0] if names else ""


def apply_master(settings: dict) -> dict:
    """Set the USB sound card's own volume to masterVolume %, so everything the
    Pi plays goes down (or up) together. Returns {ok, control, why}."""
    card = usb_card(settings.get("usbCard", ""))
    if settings.get("output") == "bluetooth" or not card:
        return {"ok": False, "control": "", "why": "Master volume works on the USB sound card; a Bluetooth soundbar has its own volume."}
    if not shutil.which("amixer"):
        return {"ok": False, "control": "", "why": "amixer isn't installed (run deploy/install_pi.sh)."}
    try:
        controls = _run(["amixer", "-c", card["id"], "scontrols"])
        name = pick_mixer_control(controls.stdout)
        if not name:
            return {"ok": False, "control": "", "why": "This sound card has no volume control; use the volume knob on the speaker."}
        res = _run(["amixer", "-c", card["id"], "sset", name, f"{int(settings['masterVolume'])}%"])
        if res.returncode:
            return {"ok": False, "control": name, "why": (res.stderr or "amixer failed").strip()[-120:]}
        return {"ok": True, "control": name, "why": ""}
    except Exception as e:
        return {"ok": False, "control": "", "why": str(e)[:120]}


def surround_ready() -> bool:
    return SURROUND_PLUGIN.is_file() and SURROUND_CONF.is_file()


# --- Tools on the Pi ---

def tools() -> dict:
    """What's installed: bluez-alsa's player and daemon, and the voice."""
    daemon = shutil.which("bluealsad") or shutil.which("bluealsa")
    return {
        "aplay": bool(shutil.which("aplay")),
        "bluealsa": bool(daemon),
        "passthrough": bool(shutil.which("bluealsa-aplay")),
        "surround": surround_ready(),
        "voice": voice_problem() == "",
    }


def voice_problem() -> str:
    import importlib.util
    if importlib.util.find_spec("kokoro_onnx") is None:
        return "The Kokoro voice isn't installed (run deploy/install_pi.sh)."
    d = Path(os.environ.get("REEL_MODEL_DIR", "") or (Path.home() / ".cache" / "sage-reels"))
    missing = [n for n in ("kokoro-v1.0.onnx", "voices-v1.0.bin") if not (d / n).is_file()]
    return f"The voice files ({', '.join(missing)}) aren't in {d} (run deploy/install_pi.sh)." if missing else ""


def _lower() -> None:
    try:
        import lowprio
        lowprio.lower(SPEAK_NICE)
    except Exception:
        pass


# --- The Pi's Wi-Fi (off frees the radio for Bluetooth audio when on Ethernet) ---

def _run(cmd: List[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def ethernet_up(root: str = "/sys/class/net") -> bool:
    """True when a wired interface has a live link."""
    try:
        for name in os.listdir(root):
            if name.startswith(("eth", "en")):
                try:
                    if Path(root, name, "carrier").read_text().strip() == "1":
                        return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def wifi_state() -> dict:
    """{available, on, ethernet}."""
    nmcli = shutil.which("nmcli")
    eth = ethernet_up()
    if not nmcli:
        return {"available": False, "on": None, "ethernet": eth}
    try:
        out = _run([nmcli, "radio", "wifi"]).stdout.strip().lower()
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "on": None, "ethernet": eth}
    return {"available": True, "on": out == "enabled", "ethernet": eth}


def set_wifi(on: bool) -> dict:
    nmcli = shutil.which("nmcli") or "/usr/bin/nmcli"
    if not on and not ethernet_up():
        raise ValueError("Plug in Ethernet first: with Wi-Fi off and no cable, the Pi would go offline.")
    proc = _run(["sudo", "-n", nmcli, "radio", "wifi", "on" if on else "off"], timeout=20)
    if proc.returncode:
        raise RuntimeError("The Pi refused (run: sudo deploy/install_pi.sh --only audio). " + proc.stderr.strip()[-120:])
    return wifi_state()


# --- The speaker ---

Emit = Callable[[dict], Awaitable[None]]


class Speaker:
    # Set by db_server: async fn(text) as a line starts playing, "" when it stops.
    on_voice: Optional[Callable[[str], Awaitable[None]]] = None
    # Also set by db_server, for the clock: async fn(asleep, call) when either changes, and async fn() after a full briefing.
    on_moment: Optional[Callable[[bool, bool], Awaitable[None]]] = None
    on_briefed: Optional[Callable[[], Awaitable[None]]] = None

    def __init__(self) -> None:
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.emit: Optional[Emit] = None
        self.phone = None            # phone_link.link, set by run()
        self._notice_at: Dict[str, float] = {}   # last announce per sender
        self._digest: Dict[str, str] = {}        # sender -> kind, waiting for the next digest line (insertion ordered)
        self._digest_count = 0
        self._battery_warned = ""             # "", "low" or "critical": the last battery warning said
        self._call_task_at: Dict[str, float] = {}
        self._quiet_mode = "normal"              # the last quiet state the page was told about
        self._call_seen: Dict[str, float] = {}   # caller -> last call (a second call within 3 minutes gets through a quiet)
        self._stats: Optional[Dict[str, dict]] = None   # who messages you (sender_rank), loaded on first use
        self._stats_saved = 0.0
        self.queue: Optional[asyncio.Queue] = None  # made in run()
        self.speaking = ""
        self.last: Optional[dict] = None
        self.error: Optional[dict] = None
        self.links: dict = {"soundbar": {"known": False, "paired": False, "connected": False, "audio": False, "name": ""}, "phoneAudio": False}
        self.music = None            # spotify.connect, set by spotify.run(): paused while Sage speaks
        self.we_connected = False
        self._day_at = 0.0                      # when Day Sense was last brought up to date
        self._goodbye_for_absence = False       # the goodbye was said early (life_mode on_leaving) for the absence now running
        self.away_since: Optional[float] = None
        self._pass: Optional[asyncio.subprocess.Process] = None
        self._pass_next = 0.0
        self._pass_paused = 0
        self._pass_device = ""
        self._pass_started = 0.0
        self.surround_broken = False  # surround didn't open; play without it until it's switched again
        self._surround_mode = ""
        self._dropped_phone_at = 0.0
        self._asked_phone_at = 0.0
        self._last_sent = ""
        self.master: dict = {"ok": None, "control": "", "why": ""}   # result of the last master volume set
        self._briefs: Dict[str, str] = {}   # briefing key -> the words, for today's kept briefing
        self._brief_ready: Optional[dict] = None   # the briefing made ahead: {key, fp, weather, line, cache}
        self._brief_at = 0.0                       # when the briefing was last (re)built, or may next be
        self._weather: Optional[dict] = None       # last weather seen: {temp_c, icon}
        self._weather_at = 0.0
        self._herald: Deque[dict] = deque(maxlen=8)   # what Herald last decided, newest last
        self._memory_at = 0.0                   # when a memory remark ("Nth late return") was last offered to a welcome/goodbye
        self._last_welcome_at = 0.0
        self._last_recap_at = 0.0
        self._last_goodbye_at = 0.0
        self._daily_day = ""      # the day whose welcome/goodbye lines are made
        self._ready: Dict[str, tuple] = {}     # kind -> (text, wav, made at): the next welcome/goodbye, made ahead
        self._recent: Dict[str, Deque[str]] = {k: deque(maxlen=8) for k in DAILY_LINES}   # lines said lately, never repeated
        self._daily_try = 0.0
        self._events_at: Dict[str, float] = {}   # when each event line was last queued
        self._soundbar_was: Optional[bool] = None   # None until the first check (no line on Sage's own restart)
        self._last_spoke_at = 0.0
        # Recap after a trip (herald_extras.recap_line)
        self._recap_until = 0.0                 # pre-existing phone notifications are collected until then
        self._recap: List[dict] = []            # {kind, who} heard while you were out
        self._recap_from = 0.0                  # when you left (epoch s)
        self._recap_idx = 0
        # Call etiquette: Herald's own lines wait while a call is on
        self._call_uids: set = set()
        self._call_until = 0.0                  # an answered call holds lines at most this long
        self._held: List[dict] = []             # lines held during the call: {kind, who, title}
        self._focus_until = 0.0                 # a focus session on the clock holds lines until then
        self._moment_sent = (False, False)      # the last (asleep, call) the clock was told
        self._wind_idx = 0
        self._heads_up_at = 0.0
        self.now: Callable[[], datetime.datetime] = datetime.datetime.now

    # --- State for the web app ---

    def snapshot(self) -> dict:
        settings = get_settings()
        now = self.now()
        return {
            "settings": {**settings, "learnedBedtime": herald_quiet.learned_label(herald_quiet.load_beds())},
            "quiet": herald_quiet.view(now),
            "tools": tools(),
            "voiceProblem": voice_problem(),
            "voices": VOICES,
            "soundbar": self.links["soundbar"],
            "phoneAudio": self.links["phoneAudio"],
            "passing": self._pass is not None and self._pass.returncode is None,
            "surroundOn": self.surround_on(settings),
            "master": self.master,
            "herald": list(self._herald),
            "usb": {"on": uses_usb(settings), "card": (usb_card(settings.get("usbCard", "")) or {}).get("name", ""),
                    "cards": [c for c in usb_cards() if c["usb"] and c["playback"]]},
            "speaking": self.speaking,
            "last": self.last,
            "error": self.error if self.error and time.time() - self.error["at"] < 600 else None,
            "wifi": wifi_state(),
            "quietNow": in_quiet(now, settings["quietStart"], settings["quietEnd"]),
        }

    async def _publish(self, force: bool = False) -> None:
        if not self.emit:
            return
        snap = await asyncio.to_thread(self.snapshot)
        key = json.dumps({k: v for k, v in snap.items() if k != "quietNow"}, sort_keys=True, default=str)
        if force or key != self._last_sent:
            self._last_sent = key
            await self.emit({"type": "SPEAKER_STATE", **snap})

    def _fail(self, message: str) -> None:
        log.info("Speaker: %s", message)
        self.error = {"message": message, "at": time.time()}
        try:
            import logstore
            logstore.warn("speaker", message)
        except Exception:
            pass

    # --- Bluetooth ---

    def _control(self):
        return getattr(self.phone, "control", None)

    async def _objects(self) -> dict:
        control = self._control()
        return await control.objects() if control else {}

    async def refresh(self) -> dict:
        settings = get_settings()
        phone_addr = ((getattr(self.phone, "link", None) or {}).get("address") or "") if self.phone else ""
        try:
            self.links = audio_links(await self._objects(), settings["address"], phone_addr)
        except Exception as e:
            log.debug("Speaker refresh failed: %s", e)
        return self.links

    async def _device(self, address: str):
        control = self._control()
        if control is None:
            raise RuntimeError("Bluetooth isn't reachable from Sage.")
        path = await control._device_path(address)
        return (await control._obj(path)).get_interface(DEVICE_IFACE)

    async def ensure_connected(self) -> bool:
        """Connect to the soundbar and wait for its audio link. True when ready."""
        settings = get_settings()
        if uses_usb(settings):
            return True
        if not settings["address"]:
            self._fail("No sound output: plug in a USB sound card or pick a soundbar.")
            return False
        links = await self.refresh()
        if links["soundbar"]["connected"]:
            return True
        try:
            device = await self._device(settings["address"])
            await asyncio.wait_for(device.call_connect(), timeout=30)
            self.we_connected = True
        except Exception as e:
            import bluetooth_control
            self._fail(f"Couldn't connect to {settings['name'] or 'the soundbar'}: {bluetooth_control.friendly(e)} "
                       "Is it on and set to Bluetooth?")
            await self._publish()
            return False
        for _ in range(10):  # the audio link follows the connection by a moment
            links = await self.refresh()
            if links["soundbar"]["audio"]:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(1.0)  # soundbars often switch input on connect; let that finish
        await self._publish()
        return self.links["soundbar"]["connected"]

    async def disconnect(self) -> None:
        settings = get_settings()
        if not settings["address"]:
            return
        await self._stop_passthrough()
        if self.music is not None:
            await self.music.pause_quietly()
        try:
            device = await self._device(settings["address"])
            await asyncio.wait_for(device.call_disconnect(), timeout=15)
        except Exception as e:
            log.info("Soundbar disconnect failed: %s", e)
        self.we_connected = False
        await self.refresh()
        await self._publish()

    async def _phone_profile(self, connect: bool) -> None:
        """Open or drop the phone's A2DP link to the Pi (the phone is the source)."""
        address = ((getattr(self.phone, "link", None) or {}).get("address") or "")
        if not address:
            return
        try:
            device = await self._device(address)
            if connect:
                await asyncio.wait_for(device.call_connect_profile(A2DP_SOURCE), timeout=20)
            else:
                await asyncio.wait_for(device.call_disconnect_profile(A2DP_SOURCE), timeout=10)
        except Exception as e:
            log.info("Phone audio %s failed: %s", "connect" if connect else "disconnect", e)

    # --- Surround ---

    def surround_on(self, settings: dict) -> bool:
        if settings["surround"] != self._surround_mode:
            # Switching it again is a fresh try after a failure.
            self._surround_mode = settings["surround"]
            self.surround_broken = False
        return settings["surround"] in SURROUND and not self.surround_broken and surround_ready()

    def device(self, settings: dict, address: str = "") -> str:
        """The ALSA device to play on: the USB sound card when that's the output,
        else the Bluetooth soundbar; through surround on either when it's on."""
        on = self.surround_on(settings)
        mode = settings["surround"] if on else "off"
        if uses_usb(settings):
            card = usb_card(settings.get("usbCard", ""))
            if card:
                return usb_output_device(card["id"], mode, on)
        return output_device(address or settings["address"], mode, on)

    def _surround_failed(self, why: str) -> None:
        self.surround_broken = True
        self._fail(f"Surround didn't open, so the soundbar plays without it ({why}). Switch it off and on to try again.")

    # --- Phone audio through the soundbar ---

    async def _start_passthrough(self, soundbar: str, phone: str) -> None:
        settings = get_settings()
        want = self.device(settings, soundbar) + "|" + settings["latency"]
        if self._pass is not None and self._pass.returncode is None:
            if self._pass_device == want:
                return
            await self._stop_passthrough()  # surround switched: restart on the new device
            self._pass_next = 0.0
        elif self._pass is not None and self._pass_device.startswith("sage_surround") \
                and time.time() - self._pass_started < 8:
            # It died straight away on the surround device: fall back to plain.
            self._pass = None
            self._surround_failed("the phone pass-through stopped at once")
            self._pass_next = 0.0
            want = self.device(settings, soundbar) + "|" + settings["latency"]
        if time.time() < self._pass_next or not shutil.which("bluealsa-aplay"):
            return
        self._pass_next = time.time() + 10  # don't spin if it keeps dying
        try:
            self._pass = await asyncio.create_subprocess_exec(
                *passthrough_cmd(want.split("|")[0], phone, settings["latency"]),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
            self._pass_device = want
            self._pass_started = time.time()
            log.info("Passing the phone's audio to the soundbar%s.", " with surround" if want.startswith("sage_surround") else "")
        except OSError as e:
            self._fail(f"Couldn't start the phone pass-through: {e}")

    async def _stop_passthrough(self) -> None:
        proc, self._pass = self._pass, None
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except asyncio.TimeoutError:
            proc.kill()

    async def wifi_guard(self) -> None:
        """Wi-Fi off and the cable gone would leave the Pi unreachable: turn it back on."""
        state = await asyncio.to_thread(wifi_state)
        if state["available"] and state["on"] is False and not state["ethernet"]:
            log.info("Ethernet is down with Wi-Fi off; turning Wi-Fi back on.")
            try:
                await asyncio.to_thread(set_wifi, True)
            except Exception as e:
                self._fail(f"Couldn't turn Wi-Fi back on: {e}")

    async def tick(self) -> None:
        """Every few seconds: keep pass-through, the phone's audio link and
        the leave-home disconnect in line with the settings."""
        settings = get_settings()
        links = await self.refresh()
        phone_addr = ((getattr(self.phone, "link", None) or {}).get("address") or "") if self.phone else ""
        home = bool(self.phone and self.phone.available and self.phone.home)
        sb = dict(links["soundbar"])
        usb = uses_usb(settings)
        if usb:
            sb["connected"] = True   # a sound card is always "connected"
        now = time.time()
        if not usb and sb["connected"] and self._soundbar_was is False:
            self.event("soundbar")
        self._soundbar_was = bool(sb["connected"])

        # Spotify has the soundbar while it plays; only one player can hold it.
        spotify_on = bool(self.music is not None and self.music.playing())
        want_pass = bool((settings["address"] or usb) and settings["phoneSpeaker"] and sb["connected"] and phone_addr and not spotify_on)
        if want_pass and links["phoneAudio"] and not self._pass_paused:
            await self._start_passthrough(settings["address"], phone_addr)
        elif not want_pass or not links["phoneAudio"]:
            if not self._pass_paused:
                await self._stop_passthrough()

        # Phone audio with nowhere to go would be silence: drop it (but not
        # just because Spotify is playing for a moment).
        if links["phoneAudio"] and not want_pass and not spotify_on and now - self._dropped_phone_at > 30:
            self._dropped_phone_at = now
            await self._phone_profile(False)
        # Soundbar up and pass-through on: invite the phone once in a while.
        if want_pass and home and not links["phoneAudio"] and now - self._asked_phone_at > 300:
            self._asked_phone_at = now
            await self._phone_profile(True)

        # Leaving home: let go of a soundbar the Pi connected.
        if home or not (self.phone and self.phone.available):
            self.away_since = None
        elif self.away_since is None:
            self.away_since = now
        leave = settings["leaveAfterMinutes"]
        if leave and self.we_connected and sb["connected"] and self.away_since and now - self.away_since > leave * 60:
            log.info("You've been away %s min; disconnecting the soundbar.", leave)
            await self.disconnect()

        await self._publish()

    # --- Speaking ---

    def say_soon(self, text: str, kind: str = "line", cache: Optional[Path] = None, meta: Optional[dict] = None) -> None:
        """Queue a line from any thread."""
        if self.loop is None or self.queue is None:
            return
        self.loop.call_soon_threadsafe(self.queue.put_nowait, {"text": text, "kind": kind, "at": time.time(), "cache": cache, "meta": meta})
        _registry_herald(kind, text, queued=True)

    async def say(self, text: str, kind: str = "line", cache: Optional[Path] = None, meta: Optional[dict] = None) -> None:
        if self.queue is not None:
            await self.queue.put({"text": text, "kind": kind, "at": time.time(), "cache": cache, "meta": meta})
            _registry_herald(kind, text, queued=True)

    def event(self, kind: str) -> bool:
        """A short line for something that just happened (any thread). Lines
        never overlap: they wait in the one queue, and a small line is skipped
        when Sage is already talking or about to, or when the same kind was said
        within its cooldown. True when queued."""
        settings = get_settings()
        now = time.time()
        if not (has_output(settings) and settings.get("chimes", True)) or self.queue is None:
            return False
        if self.speaking or not self.queue.empty() or now - self._last_spoke_at < 15:
            return False
        if not event_due(kind, self._events_at, now):
            return False
        line = event_line(kind, settings.get("callMe", ""))
        if not line:
            return False
        self._events_at[kind] = now
        self.say_soon(line, "event")
        return True

    async def _speak_loop(self) -> None:
        while True:
            job = await self.queue.get()
            if job["kind"] == "event" and (time.time() - job.get("at", 0) > EVENT_STALE_S or not self.queue.empty()):
                continue    # late, or something more important is waiting
            if job["kind"] not in CALL_EXEMPT_KINDS and self.holding():
                self._hold(job)
                continue
            try:
                await self._speak(job["text"], job["kind"], job.get("cache"), job.get("meta"))
            except Exception as e:
                self._fail(f"Speaking failed: {e}")
            finally:
                self.speaking = ""
                self._last_spoke_at = time.time()
                await self._publish()

    async def _speak(self, text: str, kind: str, cache: Optional[Path] = None, meta: Optional[dict] = None) -> None:
        settings = get_settings()
        if not has_output(settings) or not text.strip():
            return
        meta = meta or {}
        # "command" lines skip the clock's quiet hours (you asked), never your own "keep quiet" or sleep.
        if kind != "test" and self._quiet(settings, meta.get("kind", ""), meta.get("who", ""), vetted=True, clock=kind != "command"):
            log.info("Quiet; not saying: %s", text[:60])
            self._note(kind, "silent", "quiet hours or keep quiet")
            return
        problem = voice_problem()
        if problem:
            self._fail(problem)
            return
        if not shutil.which("aplay"):
            self._fail("aplay isn't installed (run deploy/install_pi.sh).")
            return
        self.speaking = text
        self.error = None
        await self._publish()
        # Make the speech while the soundbar connects; both take a few seconds.
        wav_task = asyncio.ensure_future(self._render(text, settings, chime=chime_for(kind), cache=cache))
        ready = await self.ensure_connected()
        wav = await wav_task
        if not ready or wav is None:
            return
        try:
            await self._voice(text)
            try:
                played = await self._play(wav, settings)
            finally:
                await self._voice("")
            self.last = {"text": text, "kind": kind, "at": int(time.time() * 1000)}
            self._note(kind, "spoke" if played else "silent", "" if played else "the sound didn't play")
            if played and kind == "greeting":
                await asyncio.to_thread(_store_greet_time, time.time())
            if played and kind in ("greeting", "wake"):    # the full briefing, at home or on waking
                self._tell(self.on_briefed)
        finally:
            if not cache or wav != str(cache):    # a cached line stays for the rest of the day
                try:
                    os.unlink(wav)
                except OSError:
                    pass

    async def _voice(self, text: str) -> None:
        """Tell whoever shows Sage's words (the desk clock) that `text` is
        playing now, or "" that it has stopped. Never gets in the way."""
        if self.on_voice is not None:
            try:
                await self.on_voice(text)
            except Exception as e:
                log.info("Voice hook failed: %s", e)

    def _tell(self, hook: Optional[Callable[..., Awaitable[None]]], *args: Any) -> None:
        """Run a clock hook without waiting for it (on the loop). Never gets in the way."""
        if hook is None:
            return

        async def run() -> None:
            try:
                await hook(*args)
            except Exception as e:
                log.info("Clock hook failed: %s", e)
        asyncio.ensure_future(run())

    def _moment(self, settings: Optional[dict] = None) -> None:
        """Tell the clock when you fall asleep or wake, and when a call hold starts or ends (on the loop)."""
        settings = settings or get_settings()
        asleep = self._quiet_mode == "sleep" or bool(settings.get("daySense", True) and day_sense.view()["state"] == "asleep")
        call = bool(settings.get("callEtiquette", True)) and time.time() < self._call_until
        if (asleep, call) != self._moment_sent:
            self._moment_sent = (asleep, call)
            self._tell(self.on_moment, asleep, call)

    async def _render(self, text: str, settings: dict, chime: str, cache: Optional[Path] = None) -> Optional[str]:
        if cache and cache_ok(cache):
            return str(cache)
        tmp_dir = None
        if cache:        # same disk as the cache, so the final rename can't fail across disks (the cache is on the SD card)
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp_dir = str(cache.parent)
            except OSError:
                tmp_dir = None
        fd, out = tempfile.mkstemp(prefix="sage-say-", suffix=".wav", dir=tmp_dir)
        os.close(fd)
        job = json.dumps({"text": text, "voice": settings["voice"], "speed": settings["speed"],
                          "volume": settings["volume"], "chime": chime, "out": out})
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(WORKER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, preexec_fn=_lower)
            output, _ = await asyncio.wait_for(proc.communicate(job.encode()), timeout=180)
        except asyncio.TimeoutError:
            proc.kill()
            self._fail("The voice took too long to speak.")
            return None
        if proc.returncode != 0 or not os.path.getsize(out):
            self._fail("The voice couldn't speak: " + (output.decode(errors="replace").strip().splitlines() or ["unknown error"])[-1][:200])
            try:
                os.unlink(out)
            except OSError:
                pass
            return None
        if cache:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                os.replace(out, cache)
                return str(cache)
            except OSError as e:
                try:
                    shutil.move(out, str(cache))      # across disks: copy, then remove
                    return str(cache)
                except OSError as e2:
                    log.info("Couldn't keep the cached line: %s / %s", e, e2)
        return out

    def passing(self) -> bool:
        return self._pass is not None and self._pass.returncode is None

    async def make_room(self) -> None:
        """Spotify is about to play: stop passing the phone's audio through."""
        await self._stop_passthrough()

    async def _play(self, wav: str, settings: dict) -> bool:
        """Speak over whatever is on. With Spotify's sound path up, the voice is
        mixed into it: the music fades down, Sage speaks (through the same
        surround), the music fades back. Otherwise the soundbar is free, so pause
        what's on, speak straight to it, then carry on."""
        if self.music is not None and self.music.mixable():
            ducked = await self.music.duck()
            try:
                code, err = await self.music.play_into_sink(wav)
            finally:
                if ducked:
                    await self.music.unduck()
            if not code:
                return True
            log.info("Mixing the voice into the music failed (%s); speaking directly.", err.strip()[-160:])
        self._pass_paused += 1
        media = getattr(self.phone, "media", {}) or {}
        paused_phone = bool(media.get("playing")) and self._pass is not None
        paused_music = False
        try:
            if self.music is not None:
                paused_music = await self.music.hold()
            if paused_phone:
                await self.phone.send_command("pause")
            await self._stop_passthrough()
            device = self.device(settings)
            code, err = await self._aplay(device, wav)
            if code and device.startswith("sage_surround"):
                self._surround_failed(err.strip()[-120:] or "aplay failed")
                code, err = await self._aplay(self.device(settings), wav)
            if code:
                self._fail("The soundbar didn't play it: " + err.strip()[-160:])
            return not code
        finally:
            self._pass_paused -= 1
            self._pass_next = 0.0
            if paused_music:
                await self.music.release()
            if paused_phone:
                try:
                    await self.phone.send_command("play")
                except Exception:
                    pass

    async def _aplay(self, device: str, wav: str):
        proc = await asyncio.create_subprocess_exec(
            "aplay", "-q", "-D", device, wav,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            err = b"timed out"
        return proc.returncode, err.decode(errors="replace")

    async def set_master(self) -> None:
        """Put the sound card's volume where the master slider says (at start, and when it moves)."""
        settings = get_settings()
        if int(settings.get("masterVolume", 100)) >= 100 and self.master["ok"] is None:
            return    # never touched: leave the card's own level alone
        self.master = await asyncio.to_thread(apply_master, settings)
        await self._publish()

    # --- What to say ---

    async def greeting(self, wake: bool = False, weather: Optional[dict] = None) -> str:
        settings = get_settings()
        facts = await asyncio.to_thread(self._facts, settings)
        if weather is None:
            try:
                from desk import ambient
                weather = await ambient.fetch_weather()
            except Exception:
                weather = None
        if weather:
            facts["tempC"] = round(weather["temp_c"])
            facts["sky"] = WEATHER_WORDS.get(weather.get("icon", ""), "")
        if settings["witty"]:
            prompt = WAKE_PROMPT if wake else GREETING_PROMPT
            line = await self._ai_line(facts, with_birthday(prompt) if facts.get("birthday") else prompt)
            if line:
                return line
        return template_wake(facts) if wake else template_greeting(facts)

    def _facts(self, settings: dict) -> dict:
        import life_mode
        import notifier
        prefs = notifier.get_prefs()
        tz = notifier._tz(prefs)
        now = datetime.datetime.now(tz)
        chill = life_mode.current().get("mode") == "chill"
        items = [i for i in notifier.open_items() if not i.get("isHidden") and "alarm" not in (i.get("labels") or [])]
        if chill:
            items = [i for i in items if not life_mode.hidden_in_chill(i)]
        due, overdue = notifier.plan_for_today(items, now, tz)
        habits_left = []
        try:
            habits_left = [str(h.get("name") or h.get("title") or "") for h in notifier.habits() if notifier.habit_due(h, now)]
        except Exception:
            pass
        facts = greeting_facts(now, due, overdue, chill, None, [h for h in habits_left if h], settings["callMe"])
        facts["memory"] = self._memory(settings["callMe"], late_ok=True)
        if is_birthday(settings, now):
            facts["birthday"] = True
        return facts

    async def _ai_line(self, facts: dict, prompt: str = GREETING_PROMPT, timeout: float = 8) -> str:
        try:
            import canvas_thinker
            import httpx
            key = canvas_thinker.groq_key()
            if not key:
                return ""
            model = canvas_thinker._setting("GROQ_LLM_MODEL") or canvas_thinker.GROQ_DEFAULT_MODEL
            async with httpx.AsyncClient(timeout=timeout) as client:
                for m in dict.fromkeys([model, canvas_thinker.GROQ_FALLBACK_MODEL]):
                    res = await client.post(canvas_thinker.GROQ_URL, headers={"Authorization": f"Bearer {key}"}, json={
                        "model": m, "temperature": 0.8, "max_tokens": 500,
                        "messages": [{"role": "user", "content": prompt + json.dumps(facts)}],
                    })
                    if res.status_code == 200:
                        line = clean_line(res.json()["choices"][0]["message"].get("content") or "")
                        if 20 <= len(line):
                            return line
        except Exception as e:
            log.info("Greeting AI failed, using the template: %s", e)
        return ""

    # --- Hooks ---

    def _day(self) -> str:
        return self.now().strftime("%Y-%m-%d")

    def _standing(self) -> dict:
        """How your list really stands right now (overdue, due, closed today, habits left)."""
        try:
            settings = get_settings()
            facts = self._facts(settings)
            closed = self._wind_facts().get("closed", 0)
            return standing_facts(int(facts.get("overdueCount", 0)), int(facts.get("dueCount", 0)),
                                  int(closed), len(facts.get("habitsLeft") or []))
        except Exception as e:
            log.info("Herald standing failed: %s", e)
            return {}

    async def _fresh(self, kind: str, settings: dict, trip: str = "") -> str:
        """A brand-new welcome or goodbye line, every time: Groq writes it in the
        butler voice, told what was said lately so it never repeats; without Groq,
        a curated line that wasn't used recently."""
        call_me = settings.get("callMe", "")
        recent = list(self._recent[kind])
        text = ""
        birthday = is_birthday(settings, self.now())
        if settings["witty"]:
            now = self.now()
            memory = await asyncio.to_thread(self._memory, call_me)
            if time.time() - self._memory_at < MEMORY_EVERY_S:
                memory = ""     # said lately: don't repeat the same remark in every welcome
            elif memory:
                self._memory_at = time.time()
            facts = {"partOfDay": part_of_day(now.hour), "weekday": now.strftime("%A"), "name": call_me, "avoid": recent, "memory": memory}
            if trip:
                facts["trip"] = trip                      # quick | long | again: how this return differs from an ordinary one
            prompt = DAILY_PROMPTS[kind]
            if birthday and kind == "welcome":
                facts["birthday"] = True
                prompt = with_birthday(prompt)
            text = await self._ai_line(facts, prompt)
            if text in recent:
                text = ""
        text = text or fresh_fallback(kind, call_me, recent, birthday=birthday)
        if text:
            self._recent[kind].append(text)
        return text

    async def _prepare(self, kind: str) -> None:
        """Write and voice the next line for `kind` ahead of time, so the next
        arrival or departure is as quick as a cached line was."""
        settings = get_settings()
        made_part = part_of_day(self.now().hour)
        mood = await asyncio.to_thread(self._standing)
        text = await self._fresh(kind, settings)
        if not text:
            return
        cache = speech_cache_dir() / f"ready-{kind}-{int(time.time())}.wav"
        for old in speech_cache_dir().glob(f"ready-{kind}-*.wav"):
            try:
                old.unlink()
            except OSError:
                pass
        await self._render(text, settings, chime="down" if kind == "goodbye" else "up", cache=cache)
        if cache_ok(cache):
            self._ready[kind] = (text, cache, time.time(), made_part, settings_fp(settings), mood)

    async def _say_daily(self, kind: str, trip: str = "") -> None:
        """Say a new welcome or goodbye: the one made ahead if it's still fresh
        (and the settings haven't changed), else write one now. Then make the next."""
        settings = get_settings()
        ready = self._ready.get(kind)      # kept: the same stored line plays every time
        if trip:                           # an unusual return gets a line written for it (the made-ahead one stays for the next ordinary one)
            await self.say(await self._fresh(kind, settings, trip), kind)
        elif ready and self._ready_ok_tuple(ready):
            await self.say(ready[0], kind, ready[1])
        else:
            self._ready.pop(kind, None)
            await self.say(await self._fresh(kind, settings), kind)

    def _note(self, event: str, action: str, why: str = "") -> None:
        """Remember (and log) what Herald decided, so a silent moment can be explained."""
        self._herald.append({"at": int(time.time() * 1000), "event": event, "action": action, "why": why})
        log.info("Herald: %s -> %s%s", event, action, f" ({why})" if why else "")

    # --- Keep quiet, sleep mode, learned bedtime (herald_quiet.py) ---

    def _quiet(self, settings: dict, kind: str = "", who: str = "", vetted: bool = False, clock: bool = True) -> bool:
        """True when Herald holds its tongue: the clock's quiet hours, or your own quiet / sleep / the learned
        soft bedtime. `kind` and `who` of a held line are only counted for the catch-up line, never its words.
        A call gets through when the same caller rings twice within 3 minutes (`vetted`: already decided)."""
        now = self.now()
        if clock and in_quiet(now, settings["quietStart"], settings["quietEnd"]) \
                and not (settings.get("daySense", True) and day_rhythm.learned(now)):      # once Day Sense knows your nights, the fixed hours let go
            return True
        state = herald_quiet.load()
        call = kind in CALL_KINDS
        repeat = call and vetted
        if call and not vetted:
            key, at = (who or kind).lower(), time.time()
            repeat = at - self._call_seen.get(key, 0.0) <= herald_quiet.REPEAT_CALL_S
            self._call_seen = {k: t for k, t in self._call_seen.items() if at - t <= herald_quiet.REPEAT_CALL_S}
            self._call_seen[key] = at
        held = herald_quiet.silences(state, bool(settings.get("learnBedtime", True)) and herald_quiet.soft_now(herald_quiet.load_beds(), now), call, repeat)
        if not held and clock and settings.get("daySense", True) and not (call and repeat) and self.day_view()["state"] == "asleep":
            held = True                                   # Day Sense: you are asleep (your own clock, no fixed bedtime)
        if held and kind and kind != "digest":
            herald_quiet.change(herald_quiet.hold, kind, who)
        return held

    def day_view(self) -> dict:
        """What Day Sense makes of the moment (day_sense.py), from the phone link and your own quiet state."""
        now = self.now()
        home = bool(self.phone and self.phone.available and self.phone.home)
        try:
            import life_mode
            home = home or (life_mode._watch is not None and life_mode._watch.gone_at is not None)   # inside the leave hold: maybe a flap, still home
        except Exception:
            pass
        day_sense.sync_home(home)
        before = day_sense.view()["state"]
        nights = day_rhythm.load()
        view = day_sense.evaluate(now.hour * 60 + now.minute, asked_sleep=herald_quiet.load().get("mode") == "sleep",
                                  window=day_rhythm.window(nights, now))
        after = view["state"]
        if after != before:
            try:                                          # what you do every night teaches the next one
                if after == "asleep":
                    went = datetime.datetime.fromtimestamp(day_sense.last_activity or now.timestamp(), now.tzinfo)
                    day_rhythm.save(day_rhythm.record_sleep(nights, went))
                elif before == "asleep" and after in ("waking", "active"):     # not "out": a phone that dies at night is no wake-up
                    woke = datetime.datetime.fromtimestamp(day_sense.last_activity or now.timestamp(), now.tzinfo)
                    day_rhythm.save(day_rhythm.record_wake(nights, woke))
            except Exception as e:
                log.info("Day Sense learning failed: %s", e)
        return {**view, "learned": day_rhythm.label(nights, now), "nights": len(nights)}

    def day_wrong(self) -> dict:
        """"That's wrong": you are awake. The state ends now, and a night it wrongly called sleep is forgotten, not learned."""
        now = self.now()
        if day_sense.view()["state"] == "asleep":
            night = day_rhythm.night_of(now).isoformat()
            day_rhythm.save([n for n in day_rhythm.load() if n["night"] != night])
        day_sense.focus(False)
        self._quiet_event(herald_quiet.wake)              # a "good night" sleep mode ends too
        day_sense.activity()
        return self.day_view()

    def hush(self, minutes: int = 20) -> None:
        """Something that isn't a ringing call (a call you dialled, a meeting on the PC): hold lines for a while."""
        def apply() -> None:
            self._call_until = time.time() + max(1, min(120, minutes)) * 60
            day_sense.call(self._call_until)
            self._moment()
        if self.loop:
            self.loop.call_soon_threadsafe(apply)

    def hush_off(self) -> None:
        if self.loop:
            asyncio.run_coroutine_threadsafe(self.call_over("asked"), self.loop)

    def _quiet_changed(self) -> None:
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._publish(), self.loop)

    def apply_quiet(self, mode: str, minutes: Optional[int] = None, until: Optional[float] = None) -> str:
        """quiet / sleep / off, from voice, Talk or the card. Returns the words for the page (Herald says nothing)."""
        now = self.now()
        if mode == "sleep":
            herald_quiet.set_sleep(now)
            say = "Good night. I'll keep quiet."
        elif mode == "quiet":
            herald_quiet.set_quiet(now, minutes, until)
            say = "I'll keep quiet."
        else:
            herald_quiet.set_off(now, "asked")
            say = "Back to normal."
        self._note(f"keep quiet: {mode}", "set")
        self._day_at = 0.0                                # Day Sense looks again at the next tick
        self._quiet_changed()
        return say

    def quiet_command(self, cmd: dict) -> str:
        """A parsed voice / Talk intent ({intent: quiet|sleep, ...}) done."""
        if cmd["intent"] == "sleep":
            return self.apply_quiet("sleep" if cmd.get("state") != "off" else "off")
        if cmd.get("state") == "off":
            return self.apply_quiet("off")
        until = herald_quiet.resolve_until(cmd["until"], bool(cmd.get("loose")), self.now()) if cmd.get("until") else None
        return self.apply_quiet("quiet", cmd.get("minutes"), until)

    def toggle_quiet(self) -> bool:
        """OK held on the clock (any thread): keep quiet for an hour, or end a quiet or sleep. True when Herald is now quiet."""
        day_sense.activity()
        quiet = not herald_quiet.silent(herald_quiet.load())
        self.apply_quiet("quiet" if quiet else "off", 60 if quiet else None)
        return quiet

    def answer_quiet(self, yes: bool) -> None:
        """The silent push's answer: yes keeps quiet another hour, no ends it."""
        herald_quiet.change(herald_quiet.answer, self.now().timestamp(), yes)
        self._quiet_changed()

    def on_alarm_ring(self) -> None:
        """desk calls this as a LUMO alarm starts ringing: the night is over."""
        day_sense.activity()
        self._day_at = 0.0
        try:
            herald_quiet.change(herald_quiet.on_ring, self.now().timestamp())
        except Exception as e:
            log.info("Sleep end on alarm failed: %s", e)

    def _quiet_event(self, fn: Callable[[dict, float], dict]) -> None:
        try:
            herald_quiet.change(fn, self.now().timestamp())
        except Exception as e:
            log.info("Quiet state change failed: %s", e)

    def _ask_still_quiet(self) -> None:
        """A silent push (replaces itself by tag), never a spoken line."""
        try:
            import notifier
            notifier.send_push({"title": "Still keep Herald quiet?", "body": "Herald stays quiet another hour unless you say no.",
                                "tag": "herald-quiet", "url": "/", "ttl": 3600, "silent": True, "quiet": True})
        except Exception as e:
            log.info("Quiet push failed: %s", e)

    async def quiet_tick(self) -> None:
        """Every few seconds: a quiet that ran out ends or asks again by push; held lines are counted into one line once quiet is over."""
        now = self.now()
        before = herald_quiet.load()
        if before["mode"] != self._quiet_mode:          # an alarm, your leaving or a command changed it: tell the page
            self._quiet_mode = before["mode"]
            await self._publish()
        if herald_quiet.silent(before):
            acts: List[str] = []

            def run(state: dict) -> dict:
                new, act = herald_quiet.step(state, now.timestamp())
                acts.append(act)
                return new
            after = herald_quiet.change(run)
            if acts and acts[0] == "ask":
                self._note("keep quiet", "asked", "silent push")
                await asyncio.to_thread(self._ask_still_quiet)
            if after != before:
                await self._publish()
            return
        settings = get_settings()
        if not has_output(settings) or not herald_quiet.catchup_due(before, now.timestamp(), herald_quiet.soft(now)):
            return
        await self.deliver_catchup(settings)

    async def deliver_catchup(self, settings: dict) -> None:
        """One short line for what was held. Not while away, or inside the clock's quiet hours (it waits)."""
        if not (self.phone and self.phone.available and self.phone.home) or self.holding() or self._quiet(settings):
            return
        lines: List[str] = []

        def take(state: dict) -> dict:
            new, line = herald_quiet.take_catchup(state)
            lines.append(line)
            return new
        herald_quiet.change(take)
        if lines and lines[0]:
            self._note("catch-up", "announced")
            await self.say(lines[0], "catchup")

    def _trips_today(self) -> int:
        """How many trips you have come back from today, this one included."""
        try:
            now = self.now()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            j = herald_journal.load()
            return sum(1 for t in j.get("trips", []) if (t.get("in") or 0) >= start) + (1 if herald_journal.is_out(j) else 0)
        except Exception:
            return 1

    def on_arrival(self, away_s: float = 0.0) -> None:
        """life_mode calls this (from a worker thread) whenever the phone comes back.
        Away for a long while (briefAfterHours): the day's task briefing (kept
        while your tasks are unchanged). Any other return: today's kept "welcome back"."""
        settings = get_settings()
        self._quiet_event(herald_quiet.on_arrival)       # leave, then back: a "keep quiet" is over
        self._goodbye_for_absence = False
        day_sense.arrived()
        event = f"you're back after {int(away_s // 60)} min {int(away_s % 60)} s"
        if not self.loop:
            return self._note(event, "silent", "Sage's speaker isn't running yet")
        if not settings["greet"]:
            return self._note(event, "silent", "'Welcome me home' is off")
        if not has_output(settings):
            return self._note(event, "silent", "no sound card or soundbar to play on")
        if self._quiet(settings):
            return self._note(event, "silent", "quiet hours")
        now = time.time()
        if settings.get("recap", True) and away_s >= herald_extras.RECAP_MIN_AWAY_S \
                and now - self._last_recap_at >= HERALD_GAP_S:
            self._last_recap_at = now
            self._recap, self._recap_until = [], now + RECAP_WAIT_S - 2
            asyncio.run_coroutine_threadsafe(self._deliver_recap(now - away_s), self.loop)
        if now - self._last_welcome_at < HERALD_GAP_S:
            return self._note(event, "silent", f"a greeting was said under {int(HERALD_GAP_S)} s ago")
        if now - self._last_goodbye_at < FLAP_S:
            return self._note(event, "silent", "you left under four minutes ago: the phone link flapped")
        if brief_due(away_s, float(settings.get("lastGreetAt") or 0), now, float(settings["briefAfterHours"])):
            self._last_welcome_at = now
            self._note(event, "briefing")
            asyncio.run_coroutine_threadsafe(self.greet(), self.loop)
        else:
            self._last_welcome_at = now
            trip = trip_bucket(away_s, self._trips_today())
            self._note(event, "welcome back" + (f" ({trip} trip)" if trip else ""))
            asyncio.run_coroutine_threadsafe(self._say_daily("welcome", trip), self.loop)

    def on_back_online(self, outage: dict) -> bool:
        """Called once after Sage comes back from an update, restart, reboot,
        power cut or crash. Announces only if you're home, so a return while
        you're out stays silent. Suppresses the welcome-back that would
        otherwise fire a moment later when the phone link re-settles."""
        kind = _back_online_kind(outage)
        event = f"back online ({kind})"
        settings = get_settings()
        if not self.loop:
            return self._note(event, "silent", "Sage's speaker isn't running yet")
        if not settings["greet"]:
            return self._note(event, "silent", "'Welcome me home' is off")
        if not getattr(self.phone, "home", False):
            return self._note(event, "silent", "you're not home")
        if not has_output(settings):
            return self._note(event, "silent", "no sound card or soundbar to play on")
        if self._quiet(settings):
            return self._note(event, "silent", "quiet hours")
        now = time.time()
        if now - self._last_welcome_at < HERALD_GAP_S:
            return self._note(event, "silent", f"another welcome was said under {int(HERALD_GAP_S)} s ago")
        self._last_welcome_at = now
        self._note(event, "back online")
        changes = _update_changes(outage) if kind == "update" else []

        async def announce() -> None:
            line = ""
            if settings.get("witty", True):
                line = await self._ai_line({"reason": kind, "name": settings.get("callMe", "")}, BACK_ONLINE_PROMPT, timeout=5)
            await self.say(line or BACK_ONLINE_LINES.get(kind, BACK_ONLINE_LINES["restart"]), "welcome")
            if kind == "update" and changes:
                new = ""
                if settings.get("witty", True):
                    new = await self._ai_line({"changes": changes, "name": settings.get("callMe", "")}, WHATS_NEW_PROMPT, timeout=6)
                new = new or _whats_new_fallback(changes)
                if new:
                    await self.say(new, "welcome")
        asyncio.run_coroutine_threadsafe(announce(), self.loop)
        return True

    def _may_announce(self, event: str, settings: dict, kind: str = "", who: str = "") -> bool:
        if not self.loop:
            self._note(event, "silent", "Sage's speaker isn't running yet"); return False
        if not getattr(self.phone, "home", False):
            self._note(event, "silent", "you're not home"); return False
        if not has_output(settings):
            self._note(event, "silent", "no sound card or soundbar to play on"); return False
        if self._quiet(settings, kind, who):
            self._note(event, "silent", "quiet hours"); return False
        return True

    # --- who messages you (sender_rank) ---

    def _rank_stats(self) -> Dict[str, dict]:
        if self._stats is None:
            conn = _connect()
            try:
                row = conn.execute("SELECT value FROM metadata WHERE key = ?", (STATS_KEY,)).fetchone()
            finally:
                conn.close()
            try:
                loaded = json.loads(row[0]) if row else {}
            except ValueError:
                loaded = {}
            self._stats = loaded if isinstance(loaded, dict) else {}
        return self._stats

    def _save_rank_stats(self, now: float) -> None:
        """At most once a minute: the counts are a hint, a lost minute costs nothing."""
        if self._stats is None or now - self._stats_saved < 60:
            return
        self._stats_saved = now
        self._stats = sender_rank.prune(self._stats, now)
        try:
            conn = _connect()
            try:
                conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)", (STATS_KEY, json.dumps(self._stats)))
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.info("Sender stats not saved: %s", e)

    def on_phone_notification(self, entry: dict) -> None:
        """phone_link calls this for each new notification from the phone."""
        if entry.get("preExisting"):
            return self._collect_recap(entry)
        if entry.get("category") == "missed call":
            return self._missed_call(entry)
        kind = notice_kind(entry.get("appId", ""))
        if not kind or kind == "ignored":
            return
        settings = get_settings()
        setting_key = {"whatsapp": "announceWhatsApp", "email": "announceEmail", "message": "announceMessages"}
        if not settings[setting_key.get(kind, "announceMessages")]:
            return
        sender = _BIDI_RE.sub("", entry.get("title") or "").strip()[:60]
        if kind == "email" and sender.lower() in SELF_EMAIL_SENDERS:
            return self._note(f"{kind} from {sender}", "silent", "Sage's own email: Sage speaks its own reminders")
        if kind in ("whatsapp", "message") and sender and _PHONE_NUMBER_RE.match(sender):
            if entry.get("category") == "incoming call":
                return self._unknown_call(kind, sender, settings)
            return self._note(f"{kind} from {sender}", "silent", "unknown number, skipping")
        bank = is_bank_sender(kind, sender)
        if not bank and is_sms_sender_id(entry.get("appId", ""), sender, entry.get("message") or ""):
            return self._note(f"{kind} from {sender}", "silent", "business SMS")
        message = (entry.get("message") or "").strip()
        announce_kind = kind
        if bank:
            announce_kind = "bank"
        elif kind in ("whatsapp", "message") and _REACTION_RE.match(message):
            announce_kind = "reaction"
        elif kind in ("whatsapp", "message"):
            announce_kind = link_kind(message) or kind
        now = time.time()
        # Every named sender is counted, spoken or not, so the ranking keeps learning.
        regular, rank = False, "new"
        if sender:
            stats = self._rank_stats()
            regular = sender_rank.is_regular(stats, sender, now)
            rank = "regular" if regular else "occasional" if sender.strip().lower() in stats else "new"
            sender_rank.bump(stats, sender, now)
            self._save_rank_stats(now)
        event = f"{announce_kind} from {sender or 'someone'}"
        if self.loop and kind in ("whatsapp", "message") and announce_kind not in ("reaction", "bank") and sender and message \
                and settings.get("planAware", True) and plan_watch.looks_like_plan(message):
            asyncio.run_coroutine_threadsafe(self._plan_aware(sender, message, settings), self.loop)
        if settings.get("announceRegularsOnly") and not regular:
            return self._note(event, "silent", "not someone who messages you often")
        if not self._may_announce(event, settings, announce_kind, sender):
            return
        if not entry.get("important"):
            return self._queue_digest(sender or "someone", announce_kind, event)
        # One announcement per sender per window, whatever they send. A regular
        # has the short window; a stranger waits longer. The next message after
        # the window opens a fresh one.
        key = sender.lower() or announce_kind
        gap = NOTICE_GAP_S if regular else NOTICE_GAP_STRANGER_S
        if now - self._notice_at.get(key, 0) < gap:
            return self._note(event, "silent", "same sender announced recently")
        self._notice_at[key] = now
        for k in [k for k, t in self._notice_at.items() if now - t > 4 * NOTICE_GAP_STRANGER_S]:
            del self._notice_at[k]
        facts = {"what": announce_kind, "from": sender}
        if announce_kind in _BRAIN_NOTICE_KINDS:
            facts["_body_words"] = brain_notice.body_words(message)    # for the model line's check only
        if brain.enabled() and announce_kind in _BRAIN_NOTICE_KINDS:
            # Every code rule has said "say it": the local model may only turn that into "stay quiet".
            worth = {"kind": announce_kind, "who": sender, "rank": rank, "time": self.now().strftime("%H:%M"),
                     "where": "home" if (self.phone and self.phone.available and self.phone.home) else "away", "mode": self._mode()}
            coro = self._announce_if_worth(event, announce_kind, facts, settings, worth)
        else:
            self._note(event, "announced")
            coro = self._notice(announce_kind, facts, settings)
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    @staticmethod
    def _mode() -> str:
        try:
            import life_mode
            return str(life_mode.current().get("mode") or "")
        except Exception:
            return ""

    async def _announce_if_worth(self, event: str, kind: str, facts: dict, settings: dict, worth: dict) -> None:
        """Ask the local model (never the notification text) whether this is worth speaking; only a
        confident "no" keeps quiet. Any failure or doubt says it, as before."""
        try:
            out = await asyncio.to_thread(brain.run_now, brain.JOBS["worth"], worth)
        except Exception:
            out = None
        if out and out.get("say") == "no":
            return self._note(event, "silent", "brain: low value")
        self._note(event, "announced")
        await self._notice(kind, facts, settings)

    def _queue_digest(self, sender: str, kind: str, event: str) -> None:
        """Hold an ordinary message: the first one opens a DIGEST_S window, one line ends it."""
        first = not self._digest
        self._digest.setdefault(sender, kind)
        self._digest_count += 1
        self._note(event, "held", f"in the next digest, within {DIGEST_S // 60} min")
        if first:
            asyncio.run_coroutine_threadsafe(self._send_digest(), self.loop)

    async def _send_digest(self) -> None:
        await asyncio.sleep(DIGEST_S)
        waiting, count = self._digest, self._digest_count
        self._digest, self._digest_count = {}, 0
        settings = get_settings()
        if not waiting:
            return
        if not self._may_announce("message digest", settings):
            if herald_quiet.silent(herald_quiet.load()):
                for who, kind in waiting.items():      # held by your own quiet: counted for the catch-up line
                    herald_quiet.change(herald_quiet.hold, kind, who)
            return
        if count == 1:
            (who, kind), = waiting.items()
            return await self._notice(kind, {"what": kind, "from": who}, settings)
        await self.say(digest_line(list(waiting), count, settings.get("callMe", "")), "notice", meta={"kind": "digest"})

    async def _plan_aware(self, sender: str, message: str, settings: dict) -> None:
        """A saved contact's message that reads like a plan: a draft waits in Sage, and Herald
        mentions it once. The AI only sees the blanked text; nothing is made until you add it."""
        today = self.now().date()
        known = [e.get("name", "") for e in self._rank_stats().values()]
        draft = await asyncio.to_thread(plan_watch.make_draft, sender, message, today, _plan_ask, known)
        if not draft:
            return
        drafts, new = plan_watch.add(await asyncio.to_thread(plan_watch.load), sender, message, draft, time.time())
        if not new:
            return
        await asyncio.to_thread(plan_watch.save, drafts)
        event = f"plan from {sender}"
        if self._may_announce(event, settings, "plan", sender):
            self._note(event, "announced", "draft waiting in Sage")
            await self.say(new["say"], "notice")
        else:
            self._note(event, "draft saved", "voice held")

    def _unknown_call(self, kind: str, number: str, settings: dict) -> None:
        """A call from a number you haven't saved: said once, the last digits read one by one."""
        digits = spoken_digits(number)
        event = "unknown call"
        if not self._may_announce(event, settings, "unknowncall" if digits else "unknowncallhidden", number):
            return
        self._note(event, "announced")
        announce = "unknowncall" if digits else "unknowncallhidden"
        asyncio.run_coroutine_threadsafe(self._notice(announce, {"what": announce, "from": digits}, settings), self.loop)

    def _missed_call(self, entry: dict) -> None:
        """A missed call from someone you know: a "Call X back" task, then a word about it.
        The task is made even in quiet hours or while away; only the voice waits."""
        if not self.loop:
            return
        settings = get_settings()
        name = (entry.get("title") or "").strip()[:60]
        now = time.time()
        if not settings.get("callBackTasks", True):
            return
        last = self._call_task_at.get(name.lower(), 0.0)
        if not call_tasks.should_make_task(name, last, now):
            if name and now - last <= herald_quiet.REPEAT_CALL_S and herald_quiet.silent(herald_quiet.load()):
                # Rang again within 3 minutes while you keep quiet: no second task, but the call may get through.
                if self._may_announce(f"missed call from {name}", settings, "missedcall", name):
                    asyncio.run_coroutine_threadsafe(self._notice("missedcall", {"what": "missed call", "from": name}, settings), self.loop)
                return
            return self._note(f"missed call from {name or 'someone'}", "silent", "no task: unknown caller or one made lately")
        self._call_task_at = {k: t for k, t in self._call_task_at.items() if now - t < 4 * call_tasks.CALL_TASK_GAP_S}
        self._call_task_at[name.lower()] = now
        asyncio.run_coroutine_threadsafe(self._make_call_task(name, settings), self.loop)

    async def _make_call_task(self, name: str, settings: dict) -> None:
        tz_now = self.now()
        payload = call_tasks.task_payload(name, tz_now.date().isoformat(), item_actions.utc_now().isoformat())
        try:
            item, rev = await asyncio.to_thread(item_actions.create_item, payload, call_tasks.SOURCE, "missed-call")
        except Exception as e:
            log.info("Call back task not saved: %s", e)
            return self._note(f"missed call from {name}", "silent", f"task not saved: {e}")
        if self.emit:
            await self.emit(item_actions.change_event(rev, item["id"], call_tasks.SOURCE))
        event = f"missed call from {name}"
        if self._may_announce(event, settings, "missedcall", name):
            self._note(event, "announced", "task made")
            await self._notice("missedcall", {"what": "missed call", "from": name}, settings)
        else:
            self._note(event, "task made", "voice held")

    def on_phone_battery(self, level: int) -> None:
        """phone_link calls this every few minutes with the phone's battery %."""
        day_sense.battery(level)
        stage, self._battery_warned = battery_next(level, self._battery_warned)
        if not stage:
            return
        settings = get_settings()
        if not settings["announceBattery"]:
            return
        event = f"phone battery {level}%"
        if not self._may_announce(event, settings):
            # Not said, so it may be said at the next reading.
            self._battery_warned = "" if stage == "low" else "low"
            return
        self._note(event, "announced")
        kind = "batterycritical" if stage == "critical" else "battery"
        asyncio.run_coroutine_threadsafe(self._notice(kind, {"what": "phone battery low", "percent": level}, settings), self.loop)

    async def _ai_or(self, fallback: str, facts: dict, prompt: str, settings: dict, check: bool = True) -> str:
        """Groq writes the line from `facts`; the template `fallback` stands in if Groq is
        off, fails, or (with `check`) leaves out a name it was given."""
        if not settings.get("witty", True):
            return fallback
        text = await self._ai_line(facts, prompt, timeout=6)
        if text and check:
            names = [n for k in ("messages", "emails", "missedCalls") for n in facts.get(k, [])]
            if not names_ok(text, names):
                text = ""
        return text or fallback

    async def _notice(self, kind: str, facts: dict, settings: dict) -> None:
        """Said from the local templates, or (SAGE_BRAIN, person notices) a checked line from the local
        model that sees only kind, sender and name. No notification wording goes to Groq or the model."""
        who = facts.get("from", "")
        call_me = settings.get("callMe", "")
        text = None
        if brain.enabled() and kind in _BRAIN_NOTICE_KINDS:
            out = await asyncio.to_thread(brain.run_now, brain.JOBS["notice"], {
                "kind": kind, "who": who, "callMe": call_me, "_body_words": facts.get("_body_words", ())})
            text = out and out.get("line")
        await self.say(text or notice_line(kind, who, call_me), "notice",
                       meta={"kind": kind, "who": who} if not kind.startswith("battery") else None)

    async def announce_command(self, what: str, ai_timeout: Optional[float] = None) -> str:
        """Confirm a spoken command that has been carried out ("alarm set for 6:30
        AM"): Groq phrases it as Alfred or Jarvis would, a curated line if Groq
        is unavailable (or, with `ai_timeout`, not ready in that many seconds).
        Said even in quiet hours, as it was asked for."""
        settings = get_settings()
        call_me = settings.get("callMe", "")
        text = ""
        if settings.get("witty", True):
            try:
                text = await asyncio.wait_for(self._ai_line({"what": what, "name": call_me}, COMMAND_PROMPT), ai_timeout)
            except asyncio.TimeoutError:
                text = ""
            if text and not command_line_ok(text, what):
                text = ""
        text = text or command_line(what, call_me)
        await self.say(text, "command")
        return text

    def on_leaving(self) -> None:
        """life_mode calls this soon after the phone has gone (EARLY_GOODBYE_S), well before the full leave hold,
        so the goodbye is said while you are still near the room. A flap that comes back inside the hold costs one goodbye, not a trip."""
        if self._said_goodbye_lately():
            return self._note("you're leaving", "silent", "the goodbye was already said")
        self._goodbye_for_absence = self._goodbye("you're leaving")

    def on_flap_back(self) -> None:
        """The phone came back inside the leave hold after an early goodbye: you never left, so the next real leave says goodbye again."""
        self._goodbye_for_absence = False

    def on_leave(self) -> None:
        """life_mode calls this when the phone has left for good (after the hold): the quiet states end; the goodbye
        is said here only if on_leaving did not already say it for this absence."""
        was = day_sense.view()["state"]
        self._quiet_event(herald_quiet.on_leave)         # sleep ends; a "keep quiet" ends when you are back
        day_sense.left()
        if was == "asleep":
            return self._note("you left", "silent", "Day Sense had you asleep: the phone likely died or lost Bluetooth")
        if self._said_goodbye_lately():
            return self._note("you left", "silent", "the goodbye was already said as you went")
        self._goodbye_for_absence = self._goodbye("you left")

    def _said_goodbye_lately(self) -> bool:
        """A goodbye was said for the absence now running (early, or by the Leave button): not twice. Forgotten after 10 minutes."""
        return self._goodbye_for_absence and time.time() - self._last_goodbye_at < 600

    def _goodbye(self, event: str) -> bool:
        """Say today's cached goodbye (and the weather heads-up). True when it was queued."""
        settings = get_settings()
        if not self.loop:
            self._note(event, "silent", "Sage's speaker isn't running yet")
            return False
        if not settings["goodbye"]:
            self._note(event, "silent", "'Say goodbye' is off")
            return False
        battery = getattr(self.phone, "battery", None)
        if isinstance(battery, int) and battery <= BATTERY_DYING:
            self._note(event, "silent", "your phone's battery was nearly empty, so it may just have died")
            return False
        if not has_output(settings):
            self._note(event, "silent", "no sound card or soundbar to play on")
            return False
        if self._quiet(settings):
            self._note(event, "silent", "quiet hours")
            return False
        now = time.time()
        if now - self._last_goodbye_at < HERALD_GAP_S:
            self._note(event, "silent", f"another goodbye was said under {int(HERALD_GAP_S)} s ago")
            return False
        if now - self._last_welcome_at < FLAP_S:
            self._note(event, "silent", "you were welcomed under four minutes ago: the phone link flapped")
            return False
        self._last_goodbye_at = now
        self._note(event, "goodbye")
        asyncio.run_coroutine_threadsafe(self._say_daily("goodbye"), self.loop)
        if settings.get("headsUp", True):
            asyncio.run_coroutine_threadsafe(self._heads_up(), self.loop)
        return True

    def _ready_ok(self, kind: str) -> bool:
        """The line made ahead is still usable: its file is there, the voice settings
        are as they were, and it's still the part of day it greets."""
        ready = self._ready.get(kind)
        return bool(ready and self._ready_ok_tuple(ready))

    def _ready_ok_tuple(self, ready: tuple) -> bool:
        """Kept until something it depends on changes: the part of day, how the voice is
        set, or the file itself. Not because time has passed."""
        if len(ready) > 4 and ready[4] != settings_fp(get_settings()):
            return False
        return ready[3] == part_of_day(self.now().hour) and cache_ok(ready[1])

    def _ready_all(self) -> bool:
        return all(self._ready_ok(k) for k in DAILY_LINES)

    async def ensure_daily(self) -> None:
        """Keep the welcome-back, goodbye and briefing made ahead and stored. Each is
        remade only when something it depends on changes, never because time passed."""
        mood = await asyncio.to_thread(self._standing)
        for kind in DAILY_LINES:
            ready = self._ready.get(kind)
            if self._ready_ok(kind) and not (ready and len(ready) > 5 and ready[5] != mood):
                continue
            if self.speaking or voice_problem() or not shutil.which("ffmpeg"):
                return
            self._ready.pop(kind, None)
            await self._prepare(kind)
            if not self._ready_ok(kind):      # it didn't stick: don't rebuild the voice every 2 minutes
                self._daily_try = time.time() + 900
                self._note("prepare", "retry later", f"the {kind} line wasn't kept")
                return
        await self.ensure_brief(get_settings())
        for old in list(speech_cache_dir().glob("*.wav")) + list(speech_cache_dir().glob("*.txt")):
            if not old.name.startswith("ready-") and not old.name.startswith(self._day()):
                try:
                    old.unlink()
                except OSError:
                    pass

    async def _current_weather(self) -> Optional[dict]:
        if time.time() - self._weather_at >= WEATHER_EVERY_S:
            self._weather_at = time.time()
            try:
                from desk import ambient
                w = await ambient.fetch_weather()
            except Exception:
                w = None
            if w and w.get("temp_c") is not None:
                self._weather = {"temp_c": float(w["temp_c"]), "icon": w.get("icon", "")}
        return self._weather

    async def ensure_brief(self, settings: dict) -> None:
        """Keep the day's briefing made ahead and stored. It is rebuilt only when
        something it says changes: your tasks, the weather by a degree or more (or a
        new sky), the day, or the voice settings. Never because time passed."""
        if self.speaking or voice_problem() or not shutil.which("ffmpeg") or not settings.get("greet"):
            return
        facts = await asyncio.to_thread(self._facts, settings)
        key = briefing_key(facts, self._day())
        weather = await self._current_weather()
        made, fp = self._brief_ready, settings_fp(settings)
        stale = (not made or made["key"] != key or made["fp"] != fp or not cache_ok(made["cache"])
                 or weather_changed(made["weather"], weather))
        if not stale or time.time() < self._brief_at:
            return
        self._brief_at = time.time() + BRIEF_MIN_GAP_S
        line = await self.greeting(weather=weather)
        cache = speech_cache_dir() / f"ready-brief-{int(time.time())}.wav"
        await self._render(line, settings, chime="up", cache=cache)
        if not cache_ok(cache):
            self._brief_at = time.time() + 600       # didn't stick: try again later, not every 2 minutes
            return
        for old in speech_cache_dir().glob("ready-brief-*.wav"):
            if old != cache:
                try:
                    old.unlink()
                except OSError:
                    pass
        self._brief_ready = {"key": key, "fp": fp, "weather": dict(weather) if weather else None, "line": line, "cache": cache}

    async def greet(self, kind: str = "greeting") -> str:
        """The full briefing. The same one is reused all day while your tasks are
        unchanged; a change in them makes a new one. A "test" is never kept."""
        if kind != "greeting":
            line = await self.greeting()
            await self.say(line, kind)
            return line
        settings = get_settings()
        facts = await asyncio.to_thread(self._facts, settings)
        key = briefing_key(facts, self._day())
        made = self._brief_ready
        if made and made["key"] == key and made["fp"] == settings_fp(settings) and cache_ok(made["cache"]):
            await self.say(made["line"], kind, made["cache"])      # made ahead: just play it
            return made["line"]
        cache = speech_cache_path("brief", self._day(), key, settings)
        line = self._briefs.get(key) or ("Today's briefing." if cache_ok(cache) else "")
        if not line:
            line = await self.greeting()
            self._briefs = {key: line}
        await self.say(line, kind, cache)
        return line

    # --- Call etiquette ---

    def holding(self) -> bool:
        """True while a call or a focus session is on and Herald keeps its own lines back."""
        if not get_settings().get("callEtiquette", True):
            return False
        return bool(self._call_uids) or time.time() < max(self._call_until, self._focus_until)

    def on_focus(self, until: float, finished: bool) -> None:
        """desk calls this (on the loop) when a focus session starts, moves or ends (until 0.0): what waited comes as one line."""
        self._focus_until = until
        if until or self.holding():               # still focusing, or a call is on: call_over gives what waited
            return
        held, self._held = self._held, []
        if not (self.phone and self.phone.available and self.phone.home):
            return
        call_me = get_settings().get("callMe", "")
        done = herald_extras.focus_done_line(call_me, self._wind_idx) if finished else ""
        line = " ".join(x for x in (done, herald_extras.replay_line(held, "" if done else call_me, self._wind_idx, focus=True)) if x)
        self._wind_idx += 1
        self._note("focus over", "replay" if line else "nothing held")
        if line:
            self.say_soon(line, "replay")

    def _hold(self, job: dict) -> None:
        meta = job.get("meta") or {}
        kind = meta.get("kind") or job["kind"]
        on_call = self._call_uids or time.time() < self._call_until
        self._note(job["kind"], "held", "you're on a call" if on_call else "you're focusing")
        if kind == "reaction":
            kind = "message"
        if kind in ("whatsapp", "message", "email", "reminder"):
            self._held.append({"kind": kind, "who": meta.get("who", ""), "title": meta.get("title", "")})
            del self._held[:-20]

    def on_call_event(self, event: str, uid: str = "") -> None:
        """phone_link calls this (any thread): ringing / ringing_stopped / missed."""
        if not self.loop:
            return
        def apply() -> None:
            if event == "ringing":
                self._call_uids.add(uid)
                self._call_until = time.time() + int(get_settings().get("callHoldMinutes", 5)) * 60
                day_sense.call(self._call_until)
            elif event == "ringing_stopped":
                self._call_uids.discard(uid)      # answered or not: the hold runs on until it times out or you press Call's over
            elif event == "missed":
                self._call_uids.discard(uid)
                asyncio.ensure_future(self.call_over("missed"))
            self._moment()
        self.loop.call_soon_threadsafe(apply)

    async def call_over(self, why: str = "asked") -> None:
        """The call is done (the Call's over button, a missed call, or the hold timing out): say what waited, as one line."""
        was = bool(self._call_uids) or self._call_until > 0
        day_sense.call(0.0)
        self._call_uids, self._call_until = set(), 0.0
        self._moment()
        if not was or self.holding():             # a focus session still runs: what waited comes when it ends
            return
        held, self._held = self._held, []
        settings = get_settings()
        line = herald_extras.replay_line(held, settings.get("callMe", ""), self._wind_idx)
        self._wind_idx += 1
        if line:
            line = await self._ai_or(line, {"setting": "on a call", "messages": [h["who"] for h in held if h.get("kind") in MESSAGE_KINDS and herald_extras.is_named(h.get("who", ""))],
                                            "emails": [h["who"] for h in held if h.get("kind") == "email" and herald_extras.is_named(h.get("who", ""))],
                                            "remindersCameUp": [h.get("title", "") for h in held if h.get("kind") == "reminder"], "name": settings.get("callMe", "")},
                                     RECAP_PROMPT, settings)
        self._note("call over", "replay" if line else "nothing held", why)
        if line and settings.get("callEtiquette", True):
            await self.say(line, "replay")

    # --- Return recap ---

    def _collect_recap(self, entry: dict) -> None:
        """A notification the phone already had when it reconnected: kept for the recap, never announced."""
        if time.time() > self._recap_until:
            return
        settings = get_settings()
        kind = notice_kind(entry.get("appId", ""))
        who = _BIDI_RE.sub("", entry.get("title") or "").strip()[:60]
        if entry.get("category") == "missed call":
            kind = "call"
        elif not kind or kind == "ignored":
            return
        elif not settings.get({"whatsapp": "announceWhatsApp", "email": "announceEmail"}.get(kind, "announceMessages"), True):
            return
        if not herald_extras.is_named(who):
            return                  # only people you have saved: no numbers, no blanks
        if (kind, who) not in [(r["kind"], r["who"]) for r in self._recap]:
            self._recap.append({"kind": kind, "who": who})

    def wants_existing(self) -> bool:
        """phone_link asks: should it read the phone's older notifications right now (just after you got back)?"""
        return time.time() < self._recap_until

    def _missed_reminders(self, left_at: float) -> List[str]:
        import notifier
        tz = notifier._tz(notifier.get_prefs())
        now = datetime.datetime.now(tz)
        left = datetime.datetime.fromtimestamp(left_at, tz)
        if left.date() != now.date():
            return []
        items = [i for i in notifier.open_items() if not i.get("isHidden")]
        return herald_extras.missed_reminders(items, left.strftime("%H:%M"), now.strftime("%H:%M"), now.date().isoformat())

    async def _deliver_recap(self, left_at: float) -> None:
        await asyncio.sleep(RECAP_WAIT_S)
        settings = get_settings()
        heard, self._recap = self._recap, []
        try:
            reminders = await asyncio.to_thread(self._missed_reminders, left_at)
        except Exception as e:
            log.info("Recap reminders failed: %s", e)
            reminders = []
        stats, now = self._rank_stats(), time.time()

        def ranked(kinds: tuple) -> List[str]:
            """The people who matter most first, so recap_line's four names are the right four."""
            return sender_rank.rank_names(stats, [r["who"] for r in heard if r["kind"] in kinds], now)

        line = herald_extras.recap_line(
            ranked(("whatsapp", "message")), ranked(("email",)), ranked(("call",)),
            reminders, settings.get("callMe", ""), self._recap_idx)
        self._recap_idx += 1
        if line:
            line = await self._ai_or(line, {"setting": "while you were out",
                                            "messages": [r["who"] for r in heard if r["kind"] in ("whatsapp", "message")],
                                            "emails": [r["who"] for r in heard if r["kind"] == "email"],
                                            "missedCalls": [r["who"] for r in heard if r["kind"] == "call"],
                                            "remindersSlippedBy": reminders, "name": settings.get("callMe", "")},
                                     RECAP_PROMPT, settings)
        if not line:
            return self._note("recap", "silent", "nothing to report")
        if self._quiet(settings):
            return self._note("recap", "silent", "quiet hours")
        self._note("recap", "announced")
        await self.say(line, "recap")

    # --- Wind-down ---

    def _memory(self, call_me: str, late_ok: bool = False) -> str:
        """A short remark on a pattern (late returns this week, a run of days closing tasks), or "". Needs the journal and the done list.
        The late remark is said at most once a week, by day, and only where `late_ok` (the briefing): never on arrival, never at night."""
        try:
            import notifier
            tz = notifier._tz(notifier.get_prefs())
            now = datetime.datetime.now(tz)
            late = herald_journal.late_returns(herald_journal.load(), tz, now.timestamp())
            said = float(herald_quiet._read(LATE_SAID_KEY, 0.0) or 0.0)
            if not (late_ok and 9 <= now.hour < 20 and now.timestamp() - said >= 7 * 86400):
                late = 0
            elif late >= 3:
                herald_quiet._write(LATE_SAID_KEY, now.timestamp())
            since = (now - datetime.timedelta(days=14)).date().isoformat()
            days = {str(i.get("completedAt") or "")[:10] for i in notifier.completed_since(since)}
            return herald_journal.memory_remark(late, herald_journal.closed_streak(days, now.date()), call_me)
        except Exception as e:
            log.info("Herald memory failed: %s", e)
            return ""

    async def _heads_up(self) -> None:
        """As you leave: rain, a storm or snow outside, in one short line after the goodbye."""
        if time.time() - self._heads_up_at < 1200:
            return
        weather = await self._current_weather()
        settings = get_settings()
        line = herald_extras.heads_up_line((weather or {}).get("icon", ""), settings.get("callMe", ""), self._wind_idx)
        self._wind_idx += 1
        if line:
            line = await self._ai_or(line, {"sky": (weather or {}).get("icon", ""), "name": settings.get("callMe", "")}, HEADSUP_PROMPT, settings, check=False)
        if not line:
            return self._note("heads-up", "silent", "the weather is fine")
        self._heads_up_at = time.time()
        self._note("heads-up", "announced", (weather or {}).get("icon", ""))
        await self.say(line, "headsup")

    def _wind_facts(self) -> dict:
        import notifier
        prefs = notifier.get_prefs()
        tz = notifier._tz(prefs)
        now = datetime.datetime.now(tz)
        today = now.date().isoformat()
        closed = [i for i in notifier.completed_since(today) if str(i.get("completedAt") or "")[:10] == today]
        tomorrow = (now + datetime.timedelta(days=1)).replace(hour=12, minute=0)
        items = [i for i in notifier.open_items() if not i.get("isHidden") and "alarm" not in (i.get("labels") or [])]
        due, _ = notifier.plan_for_today(items, tomorrow, tz)
        titles = [str(i.get("title") or "").strip() for i in due if str(i.get("title") or "").strip()]
        return {"closed": len(closed), "first": titles[0] if titles else None, "memory": self._memory(get_settings().get("callMe", ""))}

    async def maybe_wind_down(self) -> None:
        """Once an evening, at windDown, while you're home: what you closed today and what's first tomorrow."""
        settings = get_settings()
        at = settings.get("windDown") or ""
        now = self.now()
        today = now.strftime("%Y-%m-%d")
        if not at or settings.get("lastWindDown") == today or not has_output(settings):
            return
        if not (at <= now.strftime("%H:%M") < herald_extras_later(at)):
            return
        if not (self.phone and self.phone.available and self.phone.home):
            return
        if self.speaking or self.holding() or self._quiet(settings):
            return
        await asyncio.to_thread(_store_setting, "lastWindDown", today)
        if time.time() - max(self._last_welcome_at, self._last_recap_at) < WIND_QUIET_S:
            return self._note("wind-down", "silent", "a welcome or briefing already gave the progress under two hours ago")
        facts = await asyncio.to_thread(self._wind_facts)
        line = herald_extras.wind_down_line(facts["closed"], facts["first"], settings.get("callMe", ""), self._wind_idx, facts.get("memory", ""))
        self._wind_idx += 1
        standing = await asyncio.to_thread(self._standing)
        line = await self._ai_or(line, {"closed": facts["closed"], "overdue": standing.get("overdue", 0), "first": facts["first"],
                                        "memory": facts.get("memory", ""), "name": settings.get("callMe", "")},
                                 WIND_PROMPT, settings, check=False)
        self._note("wind-down", "announced")
        await self.say(line, "winddown")

    def on_wake(self) -> None:
        """An alarm marked "Wake me up" was stopped (called on the loop): speak
        the morning briefing, if there is a speaker and you're home."""
        settings = get_settings()
        home = bool(self.phone and self.phone.available and self.phone.home)
        if self.loop and has_output(settings) and home:
            async def brief() -> None:
                await self.say(await self.greeting(wake=True), "wake")
                await self.deliver_catchup(settings)      # what the night held, right after the morning briefing
            asyncio.ensure_future(brief())

    async def on_content_ready(self, facts: dict) -> None:
        """A scheduled post or reel finished drawing (called on the loop). Spoken only while
        you're home and the speaker is on; the email and the Pipeline still tell you otherwise."""
        settings = get_settings()
        home = bool(self.phone and self.phone.available and self.phone.home)
        if not (self.loop and has_output(settings) and home):
            return
        what = facts.get("kind", "post")
        text = await self._ai_line({**facts, "name": settings.get("callMe", "")}, CONTENT_READY_PROMPT, timeout=6)
        if not text:
            when = f" for {facts['when']}" if facts.get("when") else ""
            text = f"Your {what}{when} is ready" + (", though its time has already passed." if facts.get("late") else ".")
        await self.say(text, "content", meta={"kind": "content", "title": str(facts.get("title") or "")})

    async def on_post_due(self, facts: dict) -> None:
        """It is time to post a finished post or reel (called on the loop). Spoken only while you're home
        and the speaker is on; the push and the email go out either way."""
        settings = get_settings()
        home = bool(self.phone and self.phone.available and self.phone.home)
        if not (self.loop and has_output(settings) and home):
            return
        what = facts.get("kind", "post")
        text = await self._ai_line({**facts, "name": settings.get("callMe", "")}, POST_DUE_PROMPT, timeout=6)
        if not text:
            text = (f"Your {what} is still not posted." if facts.get("stillWaiting") else f"Time to post your {what}.")
        await self.say(text, "content", meta={"kind": "content", "title": str(facts.get("title") or "")})

    def on_reminder(self, item: dict, message: dict) -> None:
        """notifier calls this (from its worker thread) as a reminder goes out.
        Every reminder is read aloud by default (Read aloud can be switched off per
        task), except hidden tasks, which always stay silent. Only while you're home."""
        settings = get_settings()
        home = bool(self.phone and self.phone.available and self.phone.home)
        wanted = (item.get("customFields") or {}).get("readAloud") is not False and not item.get("isHidden")
        if has_output(settings) and settings["reminders"] and home and wanted:
            self.say_soon(reminder_line(message), "reminder", meta={"kind": "reminder", "title": str(message.get("title") or "").strip()})

    # --- Running ---

    async def run(self, broadcast: Emit, phone: Any) -> None:
        self.loop = asyncio.get_running_loop()
        self.emit = broadcast
        self.phone = phone
        self.queue = asyncio.Queue()
        asyncio.ensure_future(self._speak_loop())
        asyncio.ensure_future(self.set_master())
        while True:
            try:
                await self.wifi_guard()
                await self.quiet_tick()
                if time.time() - self._day_at >= 60:      # keep Day Sense current, so sleep and wake are learned at the right time
                    self._day_at = time.time()
                    await asyncio.to_thread(self.day_view)
                settings = get_settings()
                self._moment(settings)                    # sleep, wake, and a call hold that timed out
                if has_output(settings):
                    await self.tick()
                    if self._call_until and time.time() >= self._call_until:
                        await self.call_over("time")
                    await self.maybe_wind_down()
                    if time.time() - self._daily_try >= 120:
                        self._daily_try = time.time()
                        await self.ensure_daily()
            except Exception as e:
                log.debug("Speaker check failed: %s", e)
            await asyncio.sleep(CHECK_EVERY)


speaker = Speaker()
