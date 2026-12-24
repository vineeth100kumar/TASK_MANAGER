"""
notification_seen.py - which phone notifications Sage has already seen.

When the iPhone reconnects it sends every notification you have not cleared
again. Apple flags most of them "pre-existing", but not reliably. Each one is
fingerprinted (app, title, message) and the fingerprints are kept on disk, so a
notification from before this connection is recognised even when the flag is
missing, and across a Sage restart.
"""

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Dict

KEEP_S = 7 * 86400
MAX_KEPT = 500
# A re-send arrives as a burst just after the phone link is set up; later than
# this, the same words are a real new message ("ok" twice).
RESEND_WINDOW_S = int(os.getenv("SAGE_NOTIF_RESEND_WINDOW", "300"))


def _file() -> Path:
    return Path(os.getenv("SAGE_DB_PATH", "sage_sync.db")).resolve().parent / "phone_seen.json"


def fingerprint(item: dict) -> str:
    text = "\x1f".join(" ".join(str(item.get(k) or "").split()).lower() for k in ("appId", "title", "message"))
    return hashlib.sha1(text.encode()).hexdigest()[:16]


class Seen:
    def __init__(self) -> None:
        self._last: Dict[str, float] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            data = json.loads(_file().read_text())
            self._last = {str(k): float(v) for k, v in data.items()}
        except Exception:
            self._last = {}

    def _save(self, now: float) -> None:
        self._last = {k: t for k, t in self._last.items() if now - t < KEEP_S}
        if len(self._last) > MAX_KEPT:
            self._last = dict(sorted(self._last.items(), key=lambda kv: kv[1])[-MAX_KEPT:])
        try:
            path = _file()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._last))
            tmp.replace(path)
        except Exception:
            pass    # a lost write only means one re-send is announced again

    def is_resend(self, item: dict, link_up_at: float, now: float = 0.0) -> bool:
        """True when this notification is one the phone is repeating after (re)connecting.
        Always records it as seen."""
        self._load()
        now = now or time.time()
        fp = fingerprint(item)
        before = self._last.get(fp)
        # A ringing call is never judged by its words: it is gone when the call ends.
        by_words = (before is not None and before < link_up_at and 0 <= now - link_up_at <= RESEND_WINDOW_S
                    and item.get("category") != "incoming call")
        resend = bool(item.get("preExisting")) or by_words
        self._last[fp] = now
        self._save(now)
        return resend
