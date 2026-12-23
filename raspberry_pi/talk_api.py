"""
Sage Talk (the /talk/ phone app): its sign-in token and its API.

The Talk app is a second home-screen app on the phone. It can't ask for the
password on each open, so it holds a long-lived Talk token instead, made in
Settings with a normal password session. The token opens ONLY /api/talk/* (not
the token routes) and /api/voice/transcribe; every other path still needs the
password cookie or the API key (see may() and its use in db_server.py).

The Pi keeps only the SHA-256 of each token, in a `talk_tokens` table in the
same SQLite file. The table is NOT in db_server.SYNC_TABLES, so it never leaves
the Pi. The token itself is shown once, when it is made. A token is 256 random
bits, so a hash needs no salt; wrong guesses are still rationed per address.

Commands (understand, commit, undo): Talk never calls a cloud AI for commands. The one exception is
talk_ask.py: a general-knowledge question line (text only, never audio, never saved data) goes to Groq. /understand reads
the words with the rules only (plus, when SAGE_TALK_LLM is on, talk_gate's three tiny
questions to the on-Pi model, only to pick among what the rules made), keeps the real Command object for 2 minutes and
says how risky it is; /commit runs that stored object (never the text again);
/undo deletes a record Talk itself just made. Alarms and timers are not run
here: the page runs them (see /api/talk/alarm and /api/talk/timer in db_server.py).

Tiers: music and volume device intents are tiered 'read' (they run on commit
with no card), but they can reach Spotify's network. That is not AI, which Talk
never calls.
"""
import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import access_gate
import herald_quiet
from day_sense import day_sense
import talk_session

HEADER = "x-talk-token"
TOKEN_PREFIX = "/api/talk/token"          # making, listing and revoking: password session or API key only
TRANSCRIBE_PATH = "/api/voice/transcribe"

log = logging.getLogger("talk")
DB_PATH = "sage_sync.db"
router = APIRouter()
_failures: Dict[str, Deque[float]] = {}


def connect(db_path: str) -> None:
    global DB_PATH
    DB_PATH = db_path
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS talk_tokens (id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, label TEXT, created_at REAL)"
    )
    conn.commit()
    conn.close()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(label: str = "") -> dict:
    token = secrets.token_urlsafe(32)
    row = {"id": secrets.token_hex(4), "label": label.strip()[:40] or "Talk app", "createdAt": time.time()}
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT INTO talk_tokens VALUES (?, ?, ?, ?)", (row["id"], _hash(token), row["label"], row["createdAt"]))
    conn.commit()
    conn.close()
    return {**row, "token": token}


def listing() -> list:
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT id, label, created_at FROM talk_tokens ORDER BY created_at DESC").fetchall()
    conn.close()
    return [{"id": i, "label": label, "createdAt": at} for i, label, at in rows]


def revoke(token_id: str) -> bool:
    conn = sqlite3.connect(DB_PATH)
    changed = conn.execute("DELETE FROM talk_tokens WHERE id = ?", (token_id,)).rowcount
    conn.commit()
    conn.close()
    return bool(changed)


def valid(token: Optional[str]) -> bool:
    if not token:
        return False
    conn = sqlite3.connect(DB_PATH)
    hashes = [h for (h,) in conn.execute("SELECT token_hash FROM talk_tokens")]
    conn.close()
    mine = _hash(token)
    return any([hmac.compare_digest(mine, h) for h in hashes])   # a list, so every hash is compared


def allows(path: str) -> bool:
    """What a Talk token may reach. Odd paths (dot-dot, percent escapes,
    backslashes, double slashes) are never matched."""
    if ".." in path or "%" in path or "\\" in path or "//" in path:
        return False
    return path == TRANSCRIBE_PATH or (path.startswith("/api/talk/") and not path.startswith(TOKEN_PREFIX))


MAX_TRACKED = 1000


def _prune(now: float) -> None:
    """Drop old failures and empty entries, and cap how many addresses are kept."""
    for key in list(_failures):
        tries = _failures[key]
        while tries and tries[0] <= now - access_gate.WINDOW:
            tries.popleft()
        if not tries:
            del _failures[key]
    while len(_failures) >= MAX_TRACKED:
        del _failures[next(iter(_failures))]


def may(request) -> bool:
    """The request carries a good Talk token and is for a path it may reach.
    A wrong token is counted against the sender's address (like wrong passwords,
    see access_gate.py); past the limit even a right one waits."""
    token = request.headers.get(HEADER)
    # url.path is already percent-decoded, so the raw path is checked too: an
    # encoded dot-dot or slash must not slip through as a plain one.
    raw = (request.scope.get("raw_path") or b"").split(b"?")[0].decode("latin-1")
    if not token or not allows(request.url.path) or (raw and not allows(raw)):
        return False
    ip = access_gate.client_ip(request)
    now = time.time()
    _prune(now)
    tries = _failures.get(ip) or deque()
    if len(tries) >= access_gate.PER_IP_LIMIT:
        return False
    if valid(token):
        return True
    tries.append(now)
    _failures[ip] = tries
    return False


# A Talk clip is at most 20 s of 16 kHz mono (about 640 KB). Past these limits the Pi refuses it
# before reading the body, and a stuck or stolen token can't keep the speech model busy.
MAX_CLIP_BYTES = 1024 * 1024
MAX_CLIP_SECONDS = 30
MAX_CLIPS_PER_MIN = 20
MAX_CLIP_TOKENS = 100                      # token hashes tracked at once
_clips: Dict[str, Deque[float]] = {}       # token hash -> times of its clips in the last minute


class ClipTooBig(Exception):
    pass


def clip_refusal(request) -> Optional[tuple]:
    """(status, message) when a clip sent with a Talk token is too big, too long or too frequent; else None.
    A Talk upload must state its size (no chunked bodies), so the limit holds before anything is read."""
    raw = request.headers.get("content-length")
    try:
        size = int(raw) if raw is not None and raw.strip() else None
        seconds = float(request.headers.get("x-audio-seconds") or 0)
    except ValueError:
        return 400, "That clip header isn't a number."
    if size is None or size < 0:
        return 411, "A clip must say how big it is."
    if size > MAX_CLIP_BYTES or not 0 <= seconds <= MAX_CLIP_SECONDS:     # not 0 <= nan is True
        return 413, "That clip is too long."
    now = time.time()
    for key in list(_clips):
        q = _clips[key]
        while q and q[0] <= now - 60:
            q.popleft()
        if not q:
            del _clips[key]
    key = _hash(request.headers.get(HEADER) or "")
    q = _clips.get(key)
    if q is None:
        while len(_clips) >= MAX_CLIP_TOKENS:
            del _clips[next(iter(_clips))]
        q = _clips[key] = deque(maxlen=MAX_CLIPS_PER_MIN)
    if len(q) >= MAX_CLIPS_PER_MIN:
        return 429, "Too many clips. Wait a moment."
    q.append(now)
    return None


async def read_clip(request) -> bytes:
    """The body of a Talk clip, read in pieces and stopped at MAX_CLIP_BYTES whatever the header said."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_CLIP_BYTES:
            raise ClipTooBig()
    return bytes(body)


class NewToken(BaseModel):
    label: str = ""


@router.post("/api/talk/token")
def token_create(body: NewToken):
    return {"success": True, **create(body.label)}


@router.get("/api/talk/tokens")
def token_list():
    return {"success": True, "tokens": listing()}


@router.delete("/api/talk/tokens/{token_id}")
def token_revoke(token_id: str):
    if not revoke(token_id):
        return JSONResponse({"success": False, "error": "No such token"}, status_code=404)
    return {"success": True}


@router.get("/api/talk/status")
def status():
    """Reached only with a good Talk token, a password session or the API key."""
    return {"success": True, "ok": True}


# --- Commands: understand, commit, undo ---------------------------------------

PENDING_S = 120          # how long an understood command waits for its commit
UNDO_S = 60              # how long after Talk made a record it may be undone
HIGH_CONFIDENCE = 0.9    # rules this sure are never asked the yes/no, pick-one or am/pm questions
MODEL_SAVES = ("add", "remind", "event")
MAX_PENDING = 50
MAX_CREATED = 200
_pending: Dict[str, dict] = {}                 # id -> {at, kind, cmd, ctx, now, say, card}
_created: Dict[tuple, float] = {}              # (table, id) Talk made -> when
_lock = threading.Lock()                       # understand() runs on a worker thread; commit/undo on the event loop
after_device = None                            # set by db_server: async fn(result) after a device command

# Risk tiers by intent. Anything not listed is "change" (a card, then Yes).
TASK_TIER = {"query": "read", "add": "create", "remind": "create", "event": "create", "habit": "create",
             "note": "create", "complete": "change", "snooze": "change", "move": "change",
             "delete": "blocked", "remove": "blocked", "cancel": "blocked", "clear": "blocked"}
DEVICE_TIER = {"stopwatch": "read", "screen": "read", "lights": "read", "music": "read", "volume": "read",
               "now_playing": "read", "mode": "read", "briefing": "read", "quiet": "read", "sleep": "read",
               "alarm_set": "create", "timer_start": "create", "timer_add": "create", "timer": "read", "ring": "read",
               "alarm_cancel": "change", "alarm_off": "change", "alarm_on": "change"}
_LEAD = r"^(?:(?:um+|uh+|er|so|okay|ok|hey|sage|please|just|now|can you|could you|would you|will you|i want you to|i need you to|go ahead and|i want to|i wanna|i'd like to|i would like to|i need to|let's|lets|let us)[\s,]+)*"
_DELETE_WORDS = re.compile(
    _LEAD + r"(?:(?:delete|remove|erase|wipe|trash|discard|clear|cancel|destroy|nuke|purge|get rid of)\b"
    r"|(?:empty|reset|drop|throw\s+away|throw\s+out)\s+(?:everything|all\b|(?:my|the)\s+(?:inbox|tasks|reminders|events|notes|data)\b))", re.I)
PERSONAL_SAY = "That sounds personal, so I'll keep it on the Pi."
BLOCKED_SAY = "I don't delete or cancel things by voice. Do that in Sage."


def _clock() -> float:
    return time.time()


def _now():
    import datetime
    import notifier
    return datetime.datetime.now(notifier._tz(notifier.get_prefs()))


def _forget_old() -> None:
    """Caller holds _lock."""
    cutoff = _clock() - PENDING_S
    for key in [k for k, v in _pending.items() if v["at"] < cutoff]:
        del _pending[key]
    while len(_pending) >= MAX_PENDING:
        del _pending[next(iter(_pending))]
    for key in [k for k, at in _created.items() if at < _clock() - UNDO_S]:
        del _created[key]
    while len(_created) > MAX_CREATED:
        del _created[next(iter(_created))]


class Understand(BaseModel):
    text: str


class Commit(BaseModel):
    id: str
    choice: Optional[int] = None


class Undo(BaseModel):
    table: str
    id: str


def _said(cmd, now) -> str:
    """One line for what the rules understood (shown on the card)."""
    import voice_command as vc
    today = now.date()
    title = cmd.title or cmd.target or "that"
    if cmd.intent == "complete":
        return f"Mark {title} done?"
    if cmd.intent == "snooze":
        return f"Snooze {title}?"
    if cmd.intent == "move":
        return f"Move {title} {vc._say_when(cmd.date, cmd.time, today)}?".replace("  ", " ")
    if cmd.intent == "query":
        return "Checking your tasks."
    verb = {"note": "Note", "habit": "Track", "remind": "Remind you to", "event": "Book"}.get(cmd.intent, "Add")
    return f"{verb} {title}."


def _chat_result(text: str, kind) -> dict:
    """Small talk: Herald speaks the reply, worded at commit (Groq sees only the line, or a template)."""
    import talk_intent
    first = talk_intent.template(kind) if kind else "Hello."
    return _result(_store({"kind": "chat", "q": text, "cat": kind}), text, first, "read", command={"intent": "chat"})


def _result(id_, text, say, tier, card=None, command=None, client=None) -> dict:
    out = {"id": id_, "heard": text, "say": say, "tier": tier, "card": card, "command": command}
    if client:
        out["client"] = client
    return out


def _store(entry: dict) -> str:
    id_ = secrets.token_urlsafe(9)
    with _lock:
        _forget_old()
        _pending[id_] = {"at": _clock(), **entry}
    return id_


def _options_for(cmd, ctx) -> list:
    """Up to 3 existing items the words may mean, as [{id, label}]."""
    import voice_command as vc
    ranked = [it for sc, it in vc.match_items(cmd.target, ctx.items) if sc >= 0.4][:3]
    return [{"id": it["id"], "label": it.get("title") or "Untitled"} for it in ranked]


def _numbered(pick: list) -> list:
    return [{"label": o["label"], "choice": n} for n, o in enumerate(pick, 1)]


def _gate_pick(text: str, cmd, pick: list) -> bool:
    """Several tasks tie: ask the model which. True when it chose one (the command is patched)."""
    import talk_gate
    if not talk_gate.available() or cmd.confidence >= HIGH_CONFIDENCE or len(pick) < 2:
        return False
    n = talk_gate.pick_one(text, [o["label"] for o in pick])
    if not n:                                  # None (unsure) or 0 (none of them): the card asks
        return False
    cmd.target_id, cmd.title, cmd.notes, cmd.confidence = pick[n - 1]["id"], pick[n - 1]["label"], [], 0.85
    cmd.engine = "rules+gate"
    return True


def _gate_refine(text: str, cmd) -> Optional[list]:
    """One question at most. A bare hour gets am/pm; a middling rules score gets yes/no.
    None from the model changes nothing. Rules at 0.9 or more are never asked, so never overridden.
    The model never changes a time itself: when its am/pm disagrees with the rules' guess this
    returns [rules' time, model's time] and the caller makes a card for the user to tap."""
    import voice_command as vc
    import talk_gate
    if not talk_gate.available() or cmd.confidence >= HIGH_CONFIDENCE or cmd.intent == "query":
        return None
    if cmd.bare_hour and cmd.time:
        ans = talk_gate.am_pm(text, cmd.time)
        if ans:
            hour = int(cmd.time[:2]) % 12 + (12 if ans == "pm" else 0)
            theirs = f"{hour:02d}{cmd.time[2:]}"
            if theirs != cmd.time:
                # The model never changes a time by itself: it disagrees with the rules, so the user taps.
                return [cmd.time, theirs]
    elif vc.LOW_CONFIDENCE <= cmd.confidence < vc.ASK_AI_BELOW:
        ans = talk_gate.confirm_intent(text, cmd.intent)
        if ans is not None:
            cmd.confidence = vc.ASK_AI_BELOW if ans else vc.LOW_CONFIDENCE - 0.01   # "no" becomes the card
            cmd.engine = "rules+gate"
    return None


def _clock12(hhmm: str) -> str:
    h = int(hhmm[:2])
    return f"{h % 12 or 12}{hhmm[2:]} {'AM' if h < 12 else 'PM'}"


_IT = r"(?:it|that|this|that one|this one|the same one)"
_BARE_HOUR = re.compile(r"\d{1,2}(?::\d\d)?")
_STAND_IN = "Errand"         # parsed in place of the title, so a date or time in the title is never read as the new one
_FOLLOW = (
    ("done", re.compile(r"(?:(?:mark|set|tick|check|call)\s+" + _IT + r"\s+(?:as\s+)?(?:done|complete|completed|finished)"
                        r"|(?:done|finished|through)\s+with\s+" + _IT + r"|(?:finish|complete)\s+" + _IT
                        + r"|" + _IT + r"\s+is\s+(?:done|finished|complete))$", re.I)),
    ("snooze", re.compile(r"snooze\s+" + _IT + r"(?P<rest>.*)$", re.I)),
    ("move", re.compile(r"(?:make|set|change|move|push|shift|bump|put|reschedule|postpone|delay)\s+" + _IT
                        + r"\s+(?:(?:to|for|until|till|at|on|by)\s+)?(?P<when>.+)$"
                        r"|(?:do\s+)?(?:the\s+)?same(?:\s+(?:time|thing|one))?\s+(?P<when2>.+)$", re.I)),
)


def _follow_up(text: str, cmd, ctx, now, key: str):
    """The words point back ("make it 7") and the rules found no target: aim the command at the last
    item of this Talk session. Returns the new command, or the old one unchanged."""
    import talk_session
    import voice_command as vc
    last = talk_session.get(key)
    existing = cmd.intent in ("complete", "snooze", "move")
    if not last or (existing and cmd.target_id):
        return cmd
    item = next((it for it in ctx.items if it["id"] == last["last_item_id"]), None)
    if not item:                                                            # gone, done or hidden since
        return cmd
    lone = vc.Context([{**item, "title": _STAND_IN}], ctx.projects, ctx.habits)   # the only item the words can hit
    words = re.sub(_LEAD, "", text.strip().rstrip(".!?, "), flags=re.I).strip()
    for kind, pat in _FOLLOW:
        m = pat.match(words)
        if not m:
            continue
        if kind == "done":
            rewritten = f"mark {_STAND_IN} done"
        elif kind == "snooze":
            rewritten = f"snooze {_STAND_IN}" + m.group("rest")
        else:
            when = (m.group("when") or m.group("when2")).strip()
            rewritten = f"move {_STAND_IN} {'at' if _BARE_HOUR.fullmatch(when) else 'to'} {when}"
        new = vc.understand(rewritten, now, lone, use_ai=False)
        if new.intent not in ("complete", "snooze", "move"):
            return cmd
        new.raw, new.target, new.target_id, new.title = text, last["last_title"], last["last_item_id"], last["last_title"]
        new.notes, new.confidence, new.engine = [], 0.9, "rules+session"
        return new
    return cmd

_YES = r"(?:yes|yeah|yep|sure|ok|okay|please|do it)"
_NO = r"(?:no|nope|nah|later|don'?t|skip|not now)"
_YES_ANSWER = re.compile(_YES + r"(?:[\s,]+(?:" + _YES + r"|thanks|thank you))*", re.I)
_NO_ANSWER = re.compile(_NO + r"(?:[\s,]+(?:" + _NO + r"|thanks|thank you|please|it))*", re.I)
_TIME_ANSWER = re.compile(r"(?:at\s+|around\s+|for\s+)?(?:\d|noon|midnight|tomorrow|today|tonight|in\s+(?:\d|an?\s))", re.I)
EVENT_LEAD_MIN = 30
REMIND_Q = {"remind": "Want a reminder for it?", "remind_time": "What time?", "event_remind": f"Remind you {EVENT_LEAD_MIN} minutes before?"}


def _ack(text, say) -> dict:
    """A reply that changes nothing: the page runs it at once (tier read) and shows `say`."""
    return _result(_store({"kind": "ack", "say": say}), text, say, "read")


def _remind_set(text, item, remind_at, now, key) -> dict:
    """The user said yes, and that was the confirmation: a stored change the page commits at once."""
    import voice_command as vc
    day, hhmm = remind_at.split("T")
    say = f"Okay, I'll remind you {vc._say_when(day, hhmm, now.date())}."
    id_ = _store({"kind": "remind_set", "item_id": item["id"], "title": item.get("title") or "", "remind_at": remind_at, "say": say, "key": key})
    return _result(id_, text, say, "read")


def _answer_time(text: str, item: dict, now):
    """A spoken time for a reminder ("at 6", "tomorrow 9") as 'YYYY-MM-DDTHH:MM', or None."""
    import voice_command as vc
    words = re.sub(_LEAD, "", text.strip().rstrip(".!?, "), flags=re.I).strip()
    if len(words.split()) > 4 or not _TIME_ANSWER.match(words):
        return None
    words = re.sub(r"(?:^|\s)(\d{1,2}(?::\d\d)?)$", r" at \1", words).strip()       # "6", "tomorrow 9"
    new = vc.understand(f"remind me to {_STAND_IN} {words}", now, vc.Context(), use_ai=False)
    if new.intent != "remind" or new.title != _STAND_IN or not (new.date or new.time or new.in_minutes):
        return None
    if not (new.date or new.in_minutes) and item.get("dueDate"):
        new.date = item["dueDate"]
    vc._resolve_when(new, now, roll=True)
    return f"{new.date}T{new.time or '09:00'}" if new.date else None


def _answer(text: str, q: dict, now, key: str) -> Optional[dict]:
    """The reply to a question Sage asked back, or None when the words aren't an answer (or the item is gone)."""
    import datetime
    import voice_command as vc
    words = text.strip().rstrip(".!?, ")
    yes, no = bool(_YES_ANSWER.fullmatch(words)), bool(_NO_ANSWER.fullmatch(words))
    when = not (yes or no) and q["kind"] != "event_remind"      # a time ("at 6") answers a reminder question
    if not (yes or no or when):
        return None
    talk_session.clear_question(key)
    if no:
        return _ack(text, "Okay.")
    item = next((it for it in vc.load_context().items if it["id"] == q["item_id"]), None)
    if not item:
        return None
    if q["kind"] == "event_remind":
        start = datetime.datetime.fromisoformat(f"{item['dueDate']}T{item['dueTime']}")
        at = start - datetime.timedelta(minutes=EVENT_LEAD_MIN)
        if at.replace(tzinfo=None) <= now.replace(tzinfo=None):
            return _ack(text, "That's too soon for a reminder.")
        return _remind_set(text, item, at.strftime("%Y-%m-%dT%H:%M"), now, key)
    at = _answer_time(words, item, now) if when else None
    if when and not at:
        return None
    if not at and item.get("dueDate"):
        at = f"{item['dueDate']}T{item.get('dueTime') or '09:00'}"
    if at and datetime.datetime.fromisoformat(at) <= now.replace(tzinfo=None):
        at = None
    if not at:
        talk_session.ask(key, "remind_time", item["id"], [])
        return _ack(text, REMIND_Q["remind_time"])
    return _remind_set(text, item, at, now, key)


_BARE = re.compile(
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:please\s+)?"
    r"(?:(?:set|make|create|add)\s+(?:me\s+)?(?:a|an|another|the)?\s*(?P<k>reminder|task|event|alarm|timer)|remind\s+me|(?P<k2>add|create)\s+(?:a\s+)?(?:to-?do))"
    r"(?:\s+(?:please|for\s+me))*[\s?.!]*", re.I)
FILL = {"remind": ("Sure. What should I remind you about, and when?", "remind me "),
        "task": ("Sure. What's the task?", "add "),
        "event": ("Sure. What's the event, and when?", "add event "),
        "alarm": ("Sure. What time?", "set an alarm at "),
        "timer": ("Sure. For how long?", "set a timer for ")}
_VERB_START = re.compile(r"(?:remind|add|create|set|make|schedule|cancel|delete|complete|mark|move|snooze|show|list)\b", re.I)


def _bare_kind(text: str) -> Optional[str]:
    m = _BARE.fullmatch(text.strip())
    if not m:
        return None
    if m.group("k2"):
        return "task"
    k = (m.group("k") or "remind").lower()
    return "remind" if k == "reminder" else k


def _fill_reply(text: str, key: str) -> Optional[str]:
    """The follow-up to "What should I remind you about?": the words with the verb put back in front."""
    q = (talk_session.get(key) or {}).get("question")
    if not q or not q["kind"].startswith("fill_"):
        return None
    talk_session.clear_question(key)
    if _VERB_START.match(text) or _bare_kind(text):
        return text
    return FILL[q["kind"][5:]][1] + text


CLARIFY_ROUNDS = 2      # the model may ask this many follow-up questions about one line


def understand(text: str, key: str = "default") -> dict:
    """Rules only. Nothing is changed here; the command waits for /commit."""
    import voice_assistant
    import voice_command as vc
    text = (text or "").strip()[:300]
    if not text:
        return _result(None, "", "I didn't catch anything.", "read")
    now = _now()
    day_sense.activity()
    try:
        herald_quiet.command(now)              # your first command after 05:00 ends sleep mode
    except Exception as e:
        log.info("Sleep end on command failed: %s", e)
    filled = _fill_reply(text, key)
    if filled:
        text = filled
    kind = _bare_kind(text) if talk_session.enabled() else None
    if kind and talk_session.ask(key, "fill_" + kind, "", [], create=True):
        say = FILL[kind][0]
        out = _result(None, text, say, "read")
        out["ask"] = {"kind": "fill_" + kind, "say": say, "options": []}
        return out
    session = talk_session.get(key)
    rounds = 0
    q = (session or {}).get("question")
    if q and q["kind"] == "clarify":                          # the answer to "3 AM or 3 PM?": say both together and route again
        talk_session.clear_question(key)
        session = talk_session.get(key)
        if not _DELETE_WORDS.match(text):
            rounds = q.get("round", 1)
            text = f"{q['text']} \u2014 {text}"[:300]
    if session and session.get("question"):                  # Sage asked back: an answer is handled, anything else runs normally
        reply = _answer(text, session["question"], now, key)
        if reply:
            return reply
        talk_session.clear_question(key)
    import talk_intent
    ai, tried = None, False
    if talk_intent.ai_first_enabled() and not _DELETE_WORDS.match(text):       # delete words never reach the model
        ai = talk_intent.route(text)
        import llama_helper
        tried = llama_helper.status() == "ready"        # the model was asked: don't wait on it a second time
        if ai and ai["route"] == "clarify":
            if rounds >= CLARIFY_ROUNDS or not talk_session.ask(key, "clarify", "", [], create=True, text=text, round=rounds + 1):
                ai = None                                        # asked twice already (or no session): the rules decide
            else:
                out = _result(None, text, ai["ask"], "read")
                out["ask"] = {"kind": "clarify", "say": ai["ask"], "options": []}
                return out
        if not ai or _rules_first(text, key) or (ai["route"] in ("general", "chat") and _is_device(text)):   # a Sage device command never goes to Groq
            pass
        elif ai["route"] == "general":
            if talk_intent.safe_for_cloud(text):
                import talk_ask
                if talk_ask.enabled():
                    return _result(_store({"kind": "ask", "q": text}), text, "Let me look that up.", "read", command={"intent": "ask"})
            else:
                out = _rules(text, key, now, ai, tried)
                out["say"] = PERSONAL_SAY + " " + out["say"]
                return out
        elif ai["route"] == "chat":
            return _chat_result(text, talk_intent.greeting(text))
    return _rules(text, key, now, ai, tried)


def _is_device(text: str) -> bool:
    import voice_assistant
    return bool(voice_assistant.parse_device(text))


def _rules_first(text: str, key: str) -> bool:
    """Words the rules own even when the model says general/chat: a follow-up on the last item
    ("that's done", "make it 7") and Talk-knows lines ("remember that ...", which must stay on the Pi)."""
    if talk_session.enabled():
        import talk_knows
        if talk_knows.remember_fact(text) or talk_knows.is_know(text):
            return True
    if not talk_session.get(key):
        return False
    words = re.sub(_LEAD, "", text.strip().rstrip(".!?, "), flags=re.I).strip()
    return any(pat.match(words) for _kind, pat in _FOLLOW)


def _rules(text: str, key: str, now, ai: Optional[dict] = None, tried: bool = False) -> dict:
    """The rules path. `ai` is the AI-first route (None = rules-first, as before)."""
    import voice_assistant
    import voice_command as vc
    route = (ai or {}).get("route")
    if talk_session.enabled():                                  # "Talk knows you": templates on the Pi, nothing leaves it
        import talk_knows
        fact = talk_knows.remember_fact(text)
        if fact:
            id_ = _store({"kind": "remember", "fact": fact})
            return _result(id_, text, f"Remember: {fact}?", "change", card={"kind": "confirm", "options": []}, command={"intent": "remember"})
        if talk_knows.is_know(text):
            return _result(_store({"kind": "say", "say": talk_knows.know_line()}), text, "Checking what I know.", "read", command={"intent": "know"})
        line = talk_knows.day_answer(text, now, lambda: vc.load_context().items)     # open items only: hidden tasks are left out
        if line:
            return _result(_store({"kind": "say", "say": line}), text, "Checking your day.", "read",
                           command={"intent": "query", "query": "next" if re.search(r"\b(?:next|coming up)\b", text, re.I) else "day"})
    import talk_intent
    chit = talk_intent.greeting(text)                             # "hello", "thanks", "how are you": no model needed
    if chit:
        return _chat_result(text, chit)
    model_save = route == "command" and ai.get("intent") in MODEL_SAVES       # "remind me to turn off the lights" is a reminder
    device = None if model_save else voice_assistant.parse_device(text)
    if device and device["intent"] in voice_assistant._CLIENT:
        tier = DEVICE_TIER.get(device["intent"], "change")
        return _result(None, text, "The app will do that.", tier, client=voice_assistant.client_command(device))
    if device:
        tier = DEVICE_TIER.get(device["intent"], "change")
        id_ = _store({"kind": "device", "cmd": device, "now": now})
        return _result(id_, text, "Okay.", tier, card={"kind": "confirm", "options": []} if tier == "change" else None,
                       command={"intent": device["intent"]})
    if _DELETE_WORDS.match(text):
        return _result(None, text, BLOCKED_SAY, "blocked")
    ctx = vc.load_context()          # open items only: hidden tasks are left out
    cmd = vc.understand(text, now, ctx, use_ai=False)
    cmd = _follow_up(text, cmd, ctx, now, key)
    import talk_ask
    import talk_intent
    if route == "my_data" and cmd.intent != "query":            # the model says it asks about their data
        when = ai.get("when") or ""
        q = vc.understand(f"what's on {when}", now, ctx, use_ai=False) if when else None
        if q is not None and q.intent == "query":
            cmd = q
        else:
            import talk_knows
            line = talk_knows.day_answer("how's my day", now, lambda: ctx.items)
            return _result(_store({"kind": "say", "say": line}), text, "Checking your day.", "read", command={"intent": "query", "query": "day"})
    elif route == "command" and ai.get("intent") in ("add", "remind", "event", "complete", "move", "snooze") and cmd.engine != "rules+session":
        # The model understood the line: its intent and title win. The rules only turn its `when` words into a date.
        new = vc.understand(talk_intent.canonical(ai), now, ctx, use_ai=False)
        want = ai["intent"]
        if model_save and new.intent in MODEL_SAVES:
            if not (new.date or new.time or new.in_minutes or new.repeat):   # the model left the day out: keep the one the rules heard
                new.date, new.time, new.in_minutes, new.repeat, new.bare_hour = cmd.date, cmd.time, cmd.in_minutes, cmd.repeat, cmd.bare_hour
            want = new.intent = want if want != "event" or new.date or new.time else "add"     # an event needs a day or time
        if new.intent == want and new.confidence >= vc.LOW_CONFIDENCE:
            new.engine, new.raw, cmd = "llm", text, new
    if ai is None and ((cmd.intent == "add" and talk_ask.is_question(text)) or (cmd.intent in ("add", "query") and talk_ask.is_definition(text))):      # rules-first: the rules found no Sage command
        id_ = _store({"kind": "ask", "q": text})
        return _result(id_, text, "Let me look that up.", "read", command={"intent": "ask"})
    if not tried and talk_intent.unsure(text, cmd):                           # rules unsure: the on-Pi model reads the intent
        got = talk_intent.read(text)
        if got and got["intent"] == "chat":
            return _chat_result(text, None)
        if got:
            new = vc.understand(talk_intent.canonical(got), now, ctx, use_ai=False)
            if got["intent"] == "event" and new.intent == "add" and (new.date or new.time):
                new.intent = "event"                                    # the rules only say event for "meeting" words
            if new.intent == got["intent"] and new.confidence >= vc.LOW_CONFIDENCE and (got["intent"] != cmd.intent or cmd.confidence < vc.LOW_CONFIDENCE or talk_intent.chatty(cmd.title)):
                new.engine, new.raw, cmd = "llm", text, new
    tier = TASK_TIER.get(cmd.intent, "change")
    if tier == "blocked":
        return _result(None, text, BLOCKED_SAY, "blocked", command=cmd.public())
    existing = cmd.intent in ("complete", "snooze", "move")
    times = None
    if not (existing and not cmd.target_id and cmd.notes):
        times = _gate_refine(text, cmd)
    card, pick = None, []
    if existing and not cmd.target_id and cmd.notes:
        _, close, _ = vc.pick_item(cmd.target, ctx.items)
        pick = [{"id": it["id"], "label": it.get("title") or "Untitled"} for it in close[:3]]
        if _gate_pick(text, cmd, pick):
            pick, say, card = [], _said(cmd, now), {"kind": "confirm", "options": []}
        else:
            card, tier, say = {"kind": "pick", "options": _numbered(pick)}, "change", "Which one?"
    elif cmd.intent != "query" and cmd.confidence < vc.LOW_CONFIDENCE:
        pick = _options_for(cmd, ctx) if existing else []
        card, tier, say = {"kind": "unsure", "options": _numbered(pick) + [{"label": "Save to Inbox as typed", "choice": 0}]}, "change", talk_intent.UNSURE_SAY if talk_intent.enabled() else "I'm not sure what you meant."
    elif times:
        card = {"kind": "unsure", "options": [{"label": _clock12(t), "choice": n} for n, t in enumerate(times, 1)]
                + [{"label": "Save to Inbox as typed", "choice": 0}]}
        tier, say = "change", "Which time did you mean?"
    else:
        say = _said(cmd, now)
        if tier == "change":
            card = {"kind": "confirm", "options": []}
    id_ = _store({"kind": "task", "cmd": cmd, "ctx": ctx, "now": now, "pick": pick, "times": times or [], "card": card, "key": key})
    return _result(id_, text, say, tier, card=card, command=cmd.public())


def _lead_in_future(item: dict) -> bool:
    """True when a reminder EVENT_LEAD_MIN before the event is still ahead (else a yes could only fail)."""
    import datetime
    try:
        start = datetime.datetime.fromisoformat(f"{item['dueDate']}T{item['dueTime']}")
    except ValueError:
        return False
    return start - datetime.timedelta(minutes=EVENT_LEAD_MIN) > _now().replace(tzinfo=None)


def _ask_back(key: str, cmd, done: dict) -> Optional[dict]:
    """After a new task with no time, or an event: a question Sage asks back (kept in the session). None for the rest."""
    import item_shape
    item = done.get("item")
    if not item or not done.get("saved") or done.get("lowConfidence") or item_shape.is_hidden(item):
        return None
    if cmd.intent == "add" and not item.get("dueTime") and not item.get("remindAt"):
        kind = "remind"
    elif cmd.intent == "event" and item.get("dueDate") and item.get("dueTime") and _lead_in_future(item):
        kind = "event_remind"
    else:
        return None
    if not talk_session.ask(key, kind, item["id"], ["Yes", "No"]):
        return None
    return {"kind": kind, "say": REMIND_Q[kind], "options": ["Yes", "No"]}


def _created_record(cmd, done: dict) -> Optional[dict]:
    if not done.get("saved") or cmd.intent not in ("add", "remind", "event", "note", "habit"):
        return None
    if cmd.intent in ("note", "habit"):
        rec = done.get("record")
        return {"table": "notes" if cmd.intent == "note" else "habits", "id": rec["id"]} if rec else None
    item = done.get("item")
    return {"table": "workItems", "id": item["id"]} if item else None


# --- Herald: speak answers at home (verbatim; never an AI wording, never a hidden title) ---

_speaking: set = set()          # keeps fire-and-forget tasks alive until they finish
SPOKEN_CREATES = ("add", "remind", "event", "habit", "note")


def speak_enabled() -> bool:
    return os.environ.get("SAGE_TALK_SPEAK", "1").strip().lower() not in ("0", "off", "false", "no")


def _herald_ready() -> bool:
    """A speaker is set up and the phone is home (the signal Herald's reminders use)."""
    import datetime
    import notifier
    import speaker
    phone = speaker.speaker.phone
    settings = speaker.get_settings()
    if herald_quiet.silent(herald_quiet.load()):
        return False                    # "keep quiet" and sleep mode: Herald says nothing, the page shows the words
    if speaker.in_quiet(datetime.datetime.now(notifier._tz(notifier.get_prefs())), settings["quietStart"], settings["quietEnd"]):
        return False                    # "command" lines skip quiet hours in the speaker; Talk stays silent in them
    return bool(speaker.has_output(settings) and phone and getattr(phone, "available", False)
                and getattr(phone, "home", False))


def _names_hidden(text: str) -> bool:
    import claude_api
    import item_shape
    low = text.lower()
    return any((r.get("title") or "").strip().lower() in low and (r.get("title") or "").strip()
               for r in claude_api._rows("workItems") if item_shape.is_hidden(r))


async def _herald_say(text: str) -> None:
    import speaker
    try:
        await speaker.speaker.say(text, "command")        # verbatim: no wording by Groq
    except Exception as e:
        log.warning("Herald could not say a Talk answer: %s", e)


def herald_speak(text: str, hidden: Optional[bool] = None) -> bool:
    """Say `text` through Herald when SAGE_TALK_SPEAK is on, a speaker is set up and you're home.
    Returns at once (the speaking runs on its own); False when it stayed silent. Never raises."""
    try:
        if not text or not speak_enabled() or not _herald_ready() \
                or (_names_hidden(text) if hidden is None else hidden):
            return False
        task = asyncio.ensure_future(_herald_say(text))
        _speaking.add(task)
        task.add_done_callback(_speaking.discard)
        return True
    except Exception as e:
        log.warning("Herald decision failed: %s", e)
        return False


ANNOUNCE_AI_S = 2.0              # Groq gets this long to word a confirmation, then the curated line is said


def span_words(seconds: int) -> str:
    """90 -> "1 minute and 30 seconds"."""
    seconds = max(0, int(seconds))
    parts = [(seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second")]
    words = [f"{n} {u}{'' if n == 1 else 's'}" for n, u in parts if n]
    return " and ".join(words) or "0 seconds"


def herald_announce(what: str) -> bool:
    """After a Talk command worked: Groq words a short confirmation ("On it, sir. Ten minutes."), said
    when SAGE_TALK_SPEAK is on, a speaker is set up, you're home and it isn't quiet hours. Groq has
    ANNOUNCE_AI_S seconds, then the curated line. Scheduled on the speaker's loop; returns at once, never raises.
    `what` is built by the caller from numbers only (timers, alarms): never an item title."""
    try:
        import speaker
        loop = speaker.speaker.loop
        if not what or not loop or not speak_enabled() or not _herald_ready():
            return False
        asyncio.run_coroutine_threadsafe(speaker.speaker.announce_command(what, ai_timeout=ANNOUNCE_AI_S), loop)
        return True
    except Exception as e:
        log.warning("Herald announce failed: %s", e)
        return False


async def commit(id_: str, choice: Optional[int]) -> dict:
    """Run the stored command. Never reads the words again."""
    import voice_assistant
    import voice_command as vc
    with _lock:
        _forget_old()
        entry = _pending.get(id_)
    if not entry:
        return {"ok": False, "say": "That ran out of time. Say it again."}
    if entry["kind"] == "device":
        with _lock:
            _pending.pop(id_, None)
        try:
            done = await voice_assistant.execute(entry["cmd"])
        except Exception as e:
            return {"ok": False, "say": f"That didn't work: {e}"}
        if done.get("event") == "life-mode" and after_device:
            await after_device(done)
        return {"ok": done.get("ok", True), "say": done.get("say") or "Done."}     # music and volume stay quiet
    if entry["kind"] == "ack":
        with _lock:
            _pending.pop(id_, None)
        return {"ok": True, "say": entry["say"]}
    if entry["kind"] == "remember":
        import memory
        with _lock:
            _pending.pop(id_, None)
        ok = await asyncio.to_thread(memory.remember, entry["fact"])
        return {"ok": ok, "say": "Got it, I'll remember that." if ok else "I can't keep phone numbers, emails or links."}
    if entry["kind"] == "say":                           # a day or memory answer, worded on the Pi
        with _lock:
            _pending.pop(id_, None)
        hidden = await asyncio.to_thread(_names_hidden, entry["say"])
        return {"ok": True, "say": entry["say"], "spoken": herald_speak(entry["say"], hidden)}
    if entry["kind"] == "remind_set":                    # the user's "yes" was the confirmation
        import claude_api
        with _lock:
            _pending.pop(id_, None)
        try:
            await claude_api.update_record("workItems", entry["item_id"], {"remindAt": entry["remind_at"]})
        except Exception as e:
            return {"ok": False, "say": f"Sage couldn't do that: {e}"}
        return {"ok": True, "say": entry["say"]}
    if entry["kind"] == "chat":
        import talk_intent
        with _lock:
            _pending.pop(id_, None)
        if entry["cat"] == "night":                      # "good night" also turns sleep mode on; Herald stays silent
            import speaker
            await asyncio.to_thread(speaker.speaker.apply_quiet, "sleep")
            return {"ok": True, "say": talk_intent.template("night")}
        _, say = await asyncio.to_thread(talk_intent.reply, entry["q"], entry["cat"])
        return {"ok": True, "say": say, "spoken": herald_speak(say, False)}
    if entry["kind"] == "ask":
        import talk_ask
        with _lock:
            _pending.pop(id_, None)
        ok, say = await asyncio.to_thread(talk_ask.answer, entry["q"])      # the question line only, as text
        out = {"ok": ok, "say": say}
        if ok:
            hidden = await asyncio.to_thread(_names_hidden, say)
            out["spoken"] = herald_speak(say, hidden)
        return out
    cmd, card, pick, times = entry["cmd"], entry["card"], entry["pick"], entry.get("times") or []
    if card and card["kind"] in ("pick", "unsure"):
        valid = (choice is not None and 1 <= choice <= (len(times) or len(pick))) or (card["kind"] == "unsure" and choice == 0)
        if not valid:
            return {"ok": False, "say": "Tap one of the choices."}
        if times and choice:              # the rules' time or the model's: the user decides
            cmd.time, cmd.engine = times[choice - 1], "rules+gate"
        elif choice == 0:                   # Save to Inbox as typed: the existing safe default
            cmd.intent, cmd.title, cmd.confidence = "add", "", 0.0
        else:
            chosen = pick[choice - 1]
            cmd.target_id, cmd.title, cmd.notes, cmd.confidence = chosen["id"], chosen["label"], [], 0.9
    elif choice is not None:
        return {"ok": False, "say": "That command has no choices."}
    with _lock:
        _pending.pop(id_, None)
    try:
        done = await vc.execute(cmd, entry["now"], entry["ctx"])
    except Exception as e:
        return {"ok": False, "say": f"Sage couldn't do that: {e}"}
    out: Dict[str, Any] = {"ok": not done.get("clarify"), "say": done.get("say") or "Done."}
    item = done.get("item")
    if item and done.get("saved") and cmd.intent in ("add", "remind", "event", "complete", "snooze", "move"):
        talk_session.note(entry.get("key", "default"), item["id"], item.get("title") or cmd.title, cmd.intent)
    ask = _ask_back(entry.get("key", "default"), cmd, done) if out["ok"] else None
    if ask:
        out["ask"], out["say"] = ask, f"{out['say']} {ask['say']}"
    made = _created_record(cmd, done)
    if made:
        with _lock:
            _created[(made["table"], made["id"])] = _clock()
        out["created"] = made
    if out["ok"] and (cmd.intent == "query" or (made and cmd.intent in SPOKEN_CREATES)):
        hidden = await asyncio.to_thread(_names_hidden, out["say"])      # reads every row: keep it off the event loop
        out["spoken"] = herald_speak(out["say"], hidden)
    return out


async def undo(table: str, record_id: str) -> Optional[dict]:
    """Delete one record Talk just made, and nothing else. None when it may not."""
    import claude_api
    with _lock:
        _forget_old()
        if _created.pop((table, record_id), None) is None:
            return None
    try:
        await claude_api.delete_record(table, record_id)
    except claude_api.ApiError:
        pass                              # already gone
    return {"ok": True, "say": "Undone."}


@router.post("/api/talk/understand")
async def talk_understand(body: Understand, request: Request):
    import asyncio
    token = request.headers.get(HEADER)
    key = _hash(token)[:16] if token else "default"       # per Talk token; never the token itself
    return {"success": True, **await asyncio.to_thread(understand, body.text, key)}


@router.post("/api/talk/commit")
async def talk_commit(body: Commit):
    return {"success": True, **await commit(body.id, body.choice)}


@router.post("/api/talk/undo")
async def talk_undo(body: Undo):
    out = await undo(body.table, body.id)
    if out is None:
        return JSONResponse({"success": False, "ok": False, "say": "Talk can only undo what it just made."}, status_code=403)
    return {"success": True, **out}


@router.post("/api/talk/warm")
def talk_warm():
    """Called when the Talk page opens: start the Whisper worker, then the model helper (only when
    SAGE_TALK_LLM is on). A plain def, so FastAPI runs it in a thread: llama_helper's lock can be
    held for a moment by a stop or a start, which must not block the event loop. Returns at once;
    loading goes on in the background."""
    import llama_helper
    import local_stt
    local_stt.warm()
    if llama_helper.talk_enabled():
        llama_helper.warm()
    return {"success": True, "llm": llama_helper.status(), "enabled": llama_helper.talk_enabled()}


@router.get("/api/talk/llm-status")
def talk_llm_status():
    import llama_helper
    return {"success": True, "llm": llama_helper.status(), "enabled": llama_helper.talk_enabled()}
