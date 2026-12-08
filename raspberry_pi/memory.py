"""memory.py - the local AI's small memory ("plan B": Sage's own copy of Hermes Agent's memory pattern).

Two plain files in data_dir()/brain-memory/: USER.md (who the user is, max 1500 chars) and MEMORY.md
(max 60 lines, one fact per line, each "YYYY-MM-DD fact", the oldest dropped first). The API is small on
purpose so a Hermes Agent memory can replace this module later: context, remember, forget, all, user,
set_user. Never stores phone numbers, emails or links. One lock, atomic writes (tmp + os.replace).

SAGE_BRAIN_MEMORY=hermes makes the same API read and write Hermes Agent's own files instead (hermes-agent 0.19.0,
tools/memory_tool.py): $SAGE_HERMES_HOME (default ~/.hermes)/memories/MEMORY.md and USER.md, entries joined by
"\n§\n" (no trailing newline), caps 2200 chars (MEMORY) and 1375 chars (USER) for the whole file. Hermes Agent
and Sage then share one memory. If that home folder is missing, one log line and the plan B files are used.
"""

from __future__ import annotations

import contextlib
import datetime
import os
import re
import threading
from pathlib import Path
from typing import List

try:
    import fcntl
except ImportError:  # not on Windows' Python; the Pi has it
    fcntl = None

USER_MAX = 1500
MEMORY_LINES = 60
FACT_MAX = 160
CONTEXT_MAX = 600
TOP_FACTS = 3

HERMES_DELIM = "\n§\n"  # Hermes Agent's ENTRY_DELIMITER
HERMES_MEMORY_MAX = 2200  # Hermes memory_char_limit default
HERMES_USER_MAX = 1375  # Hermes user_char_limit default

_lock = threading.RLock()
_hermes_warned = False

_PHONE = re.compile(r"\d{7,}|\b\d{5}[\s.-]\d{5}\b|\+\d[\d\s().-]{6,}\d|\(?\d{2,4}\)?[\s.-]\d{3,4}[\s.-]\d{3,4}")
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_URL = re.compile(r"https?:|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|in|co|app|dev|me)\b", re.I)
_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (.+)$")


def _dir() -> Path:
    import data_dir
    return data_dir.data_dir() / "brain-memory"


def hermes_dir() -> "Path | None":
    """Hermes Agent's memories folder when SAGE_BRAIN_MEMORY=hermes and its home exists, else None (plan B)."""
    global _hermes_warned
    if os.environ.get("SAGE_BRAIN_MEMORY", "").strip().lower() != "hermes":
        return None
    home = Path(os.environ.get("SAGE_HERMES_HOME") or "~/.hermes").expanduser()
    if home.is_dir():
        return home / "memories"
    if not _hermes_warned:
        _hermes_warned = True
        print(f"memory: SAGE_BRAIN_MEMORY=hermes but {home} is missing, using the plan B files")
    return None


@contextlib.contextmanager
def _locked(name: str):
    """The process lock, plus Hermes Agent's own flock file (<name>.lock) when sharing its folder."""
    with _lock:
        hd = hermes_dir()
        if hd is None or fcntl is None:
            yield
            return
        try:
            hd.mkdir(parents=True, exist_ok=True)
            fd = open(hd / (name + ".lock"), "a+", encoding="utf-8")
        except OSError:
            yield
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fd.close()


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
    hd = hermes_dir()
    path = (hd or _dir()) / "USER.md"
    if not path.exists():
        seed = _seed()
        if seed or hd is None:  # never create an empty file in Hermes's folder
            _write(path, seed)
    return path


def user() -> str:
    with _lock:
        try:
            return _read(_user_path()).strip()
        except OSError:
            return ""


def set_user(text: str) -> bool:
    hd = hermes_dir()
    text = str(text or "").strip()[:HERMES_USER_MAX if hd else USER_MAX]
    if _refused(text):
        return False
    with _locked("USER.md"):
        try:
            _write((hd or _dir()) / "USER.md", text)
        except OSError:
            return False
    return True


def _lines() -> List[str]:
    """Plan B: the dated lines. Hermes: every entry as written (Hermes Agent's own have no date)."""
    hd = hermes_dir()
    if hd is not None:
        raw = _read(hd / "MEMORY.md")
        return [e.strip() for e in raw.split(HERMES_DELIM) if e.strip()]
    return [ln.strip() for ln in _read(_dir() / "MEMORY.md").splitlines() if _LINE.match(ln.strip())]


def _save_lines(lines: List[str]) -> None:
    hd = hermes_dir()
    if hd is None:
        _write(_dir() / "MEMORY.md", "".join(ln + "\n" for ln in lines[-MEMORY_LINES:]))
        return
    while len(HERMES_DELIM.join(lines)) > HERMES_MEMORY_MAX and len(lines) > 1:
        del lines[0]  # oldest dropped first, like plan B's 60 lines
    _write(hd / "MEMORY.md", HERMES_DELIM.join(lines))


def _split(ln: str):
    m = _LINE.match(ln)
    return (m.group(1), m.group(2)) if m else ("", " ".join(ln.split()))


def all() -> List[dict]:
    with _lock:
        return [{"index": i, "date": d, "text": t} for i, (d, t) in enumerate(map(_split, _lines()))]


def remember(fact: str) -> bool:
    fact = " ".join(str(fact or "").split())[:FACT_MAX]
    if not fact or _refused(fact):
        return False
    with _locked("MEMORY.md"):
        lines = _lines()
        if any(_split(ln)[1].lower() == fact.lower() for ln in lines):
            return True
        lines.append(f"{datetime.date.today().isoformat()} {fact}")
        try:
            _save_lines(lines)
        except OSError:
            return False
    return True


def forget(index: int) -> bool:
    with _locked("MEMORY.md"):
        lines = _lines()
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(lines):
            return False
        del lines[index]
        try:
            _save_lines(lines)
        except OSError:
            return False
    return True


def _words(s: str) -> set:
    return set(re.findall(r"[a-z0-9]{3,}", s.lower()))


def context(query: str) -> str:
    """USER text plus the 3 MEMORY lines that share most words with the query, at most 600 characters."""
    with _lock:
        who = " ".join(user().replace("§", " ").split())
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
