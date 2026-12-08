"""memory.py - the local AI's small memory ("plan B": Sage's own copy of Hermes Agent's memory pattern).

Two plain files in data_dir()/brain-memory/: USER.md (who the user is, max 1500 chars) and MEMORY.md
(max 60 lines, one fact per line, each "YYYY-MM-DD fact", the oldest dropped first). The API is small on
purpose so a Hermes Agent memory can replace this module later: context, remember, forget, all, user,
set_user. Never stores phone numbers, emails or links. One lock, atomic writes (tmp + os.replace).
"""

from __future__ import annotations

import datetime
import os
import re
import threading
from pathlib import Path
from typing import List

USER_MAX = 1500
MEMORY_LINES = 60
FACT_MAX = 160
CONTEXT_MAX = 600
TOP_FACTS = 3

_lock = threading.RLock()

_PHONE = re.compile(r"\d{7,}|\b\d{5}[\s.-]\d{5}\b|\+\d[\d\s().-]{6,}\d|\(?\d{2,4}\)?[\s.-]\d{3,4}[\s.-]\d{3,4}")
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_URL = re.compile(r"https?:|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|in|co|app|dev|me)\b", re.I)
_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (.+)$")


def _dir() -> Path:
    import data_dir
    return data_dir.data_dir() / "brain-memory"


def _refused(text: str) -> bool:
    return bool(_PHONE.search(text) or _EMAIL.search(text) or _URL.search(text))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _seed() -> str:
    """First USER.md, from Sage settings: what Herald calls you and your time zone. Nothing else."""
    parts: List[str] = []
    try:
        import speaker
        call_me = str(speaker.get_settings().get("callMe") or "").strip()
        if call_me:
            parts.append(f"Call the user {call_me}.")
    except Exception:
        pass
    try:
        import notifier
        prefs = notifier.get_prefs()
        if prefs.get("timezoneChosen") and prefs.get("timezone"):
            parts.append(f"Time zone: {prefs['timezone']}.")
    except Exception:
        pass
    text = " ".join(parts)[:USER_MAX]
    return "" if _refused(text) else text


def _user_path() -> Path:
    path = _dir() / "USER.md"
    if not path.exists():
        _write(path, _seed())
    return path


def user() -> str:
    with _lock:
        try:
            return _read(_user_path()).strip()
        except OSError:
            return ""


def set_user(text: str) -> bool:
    text = str(text or "").strip()[:USER_MAX]
    if _refused(text):
        return False
    with _lock:
        try:
            _write(_dir() / "USER.md", text)
        except OSError:
            return False
    return True


def _lines() -> List[str]:
    return [ln.strip() for ln in _read(_dir() / "MEMORY.md").splitlines() if _LINE.match(ln.strip())]


def all() -> List[dict]:
    with _lock:
        out = []
        for i, ln in enumerate(_lines()):
            m = _LINE.match(ln)
            out.append({"index": i, "date": m.group(1), "text": m.group(2)})
        return out


def remember(fact: str) -> bool:
    fact = " ".join(str(fact or "").split())[:FACT_MAX]
    if not fact or _refused(fact):
        return False
    with _lock:
        lines = _lines()
        if any(_LINE.match(ln).group(2).lower() == fact.lower() for ln in lines):
            return True
        lines.append(f"{datetime.date.today().isoformat()} {fact}")
        try:
            _write(_dir() / "MEMORY.md", "\n".join(lines[-MEMORY_LINES:]) + "\n")
        except OSError:
            return False
    return True


def forget(index: int) -> bool:
    with _lock:
        lines = _lines()
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(lines):
            return False
        del lines[index]
        try:
            _write(_dir() / "MEMORY.md", "".join(ln + "\n" for ln in lines))
        except OSError:
            return False
    return True


def _words(s: str) -> set:
    return set(re.findall(r"[a-z0-9]{3,}", s.lower()))


def context(query: str) -> str:
    """USER text plus the 3 MEMORY lines that share most words with the query, at most 600 characters."""
    with _lock:
        who = " ".join(user().split())
        want = _words(query)
        scored = []
        for f in all():
            n = len(want & _words(f["text"]))
            if n:
                scored.append((n, f["index"], f["text"]))
        scored.sort(key=lambda t: (-t[0], -t[1]))
        facts = " ".join(t[2] for t in scored[:TOP_FACTS])
    if facts:
        facts = facts[:CONTEXT_MAX]
        who = who[:max(0, CONTEXT_MAX - len(facts) - 1)]
    return " ".join(p for p in (who[:CONTEXT_MAX], facts) if p)[:CONTEXT_MAX]
