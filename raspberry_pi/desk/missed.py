"""
missed.py - what the phone got while you were out, for the clock's Missed
screen (firmware 2.25+). Kept in memory only, never written or logged, and it
only ever says who something is from, not what it says.
"""

from typing import List, Optional

from desk.controller import SAGE_COLOR, fit

MAX_APPS = 3
APP_LEN, TEXT_LEN = 19, 39     # the firmware's buffers, less the terminating 0
# Apps whose notification title is content (a headline), not who it's from.
NO_NAMES = {"com.linkedin.LinkedIn"}


def who(note: dict) -> Optional[dict]:
    """{app, sender, color} for a notification worth counting, else None. The
    same things Herald stays silent about are left out: quiet apps, unknown
    numbers, business and promo texts, and Sage's own email."""
    import speaker   # its filters; imported here so the desk doesn't need the voice to start

    category = note.get("category")
    if category == "incoming call":
        return None
    app_id = note.get("appId", "")
    app = note.get("app") or "iPhone"
    kind = speaker.notice_kind(app_id)
    title = speaker._BIDI_RE.sub("", note.get("title") or "").strip()
    call = category == "missed call"
    if kind == "ignored":
        return None
    if call or kind in ("whatsapp", "message"):
        if not title or speaker._PHONE_NUMBER_RE.match(title):
            return None
    if not call and kind in ("whatsapp", "message") and not speaker.is_bank_sender(kind, title) \
            and speaker.is_sms_sender_id(app_id, title, note.get("message") or ""):
        return None
    if kind == "email" and title.lower() in speaker.SELF_EMAIL_SENDERS:
        return None
    named = (call or kind) and app_id not in NO_NAMES and title.lower() != app.lower()
    return {"app": app, "sender": fit(title, TEXT_LEN) if named else "", "color": note.get("color") or SAGE_COLOR}


def summary(entries: List[dict]) -> List[dict]:
    """The MISSED list: by app, newest first, from entries in arrival order."""
    apps: dict = {}
    for e in reversed(entries):
        apps.setdefault(e["app"], []).append(e)
    out = []
    for app, mine in list(apps.items())[:MAX_APPS]:
        names = []
        for e in mine:
            name = e["sender"]
            if name and name not in names and len(", ".join(names + [name])) <= TEXT_LEN:
                names.append(name)
        out.append({"app": fit(app, APP_LEN), "text": ", ".join(names) or f"{len(mine)} new",
                    "n": min(len(mine), 99), "color": mine[0]["color"]})
    return out
