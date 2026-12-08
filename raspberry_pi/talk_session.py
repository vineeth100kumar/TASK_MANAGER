"""Sage Talk's short memory of the last item, so "make it 7" or "mark it done" has a target.

One entry per Talk token (the caller passes a key; "default" with no token), kept in memory
only and forgotten after 180 s idle. It holds the last item's id, title and intent, never the
spoken words. SAGE_TALK_CHAT=0 turns it off: get() then always returns None.
"""
import os
import threading
import time
from typing import Dict, Optional

TTL_S = 180
MAX_KEYS = 100
_lock = threading.Lock()
_sessions: Dict[str, dict] = {}


def enabled() -> bool:
    return os.environ.get("SAGE_TALK_CHAT", "1") != "0"


def get(key: str) -> Optional[dict]:
    """{last_item_id, last_title, last_intent, at} or None (none, expired, or switched off)."""
    if not enabled():
        return None
    with _lock:
        entry = _sessions.get(key or "default")
        if entry and time.time() - entry["at"] > TTL_S:
            del _sessions[key or "default"]
            return None
        return dict(entry) if entry else None


def note(key: str, item_id: str, title: str, intent: str) -> None:
    if not item_id:
        return
    with _lock:
        now = time.time()
        for k in [k for k, v in _sessions.items() if now - v["at"] > TTL_S]:
            del _sessions[k]
        _sessions.pop(key or "default", None)
        while len(_sessions) >= MAX_KEYS:
            del _sessions[next(iter(_sessions))]
        _sessions[key or "default"] = {"last_item_id": item_id, "last_title": title or "", "last_intent": intent, "at": now}


def clear(key: str) -> None:
    with _lock:
        _sessions.pop(key or "default", None)
