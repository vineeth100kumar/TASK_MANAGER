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

Note: with SAGE_TALK_LOCAL_ONLY off, a Talk token can also spend the Groq
transcription quota through /api/voice/transcribe.
"""
import hashlib
import hmac
import secrets
import sqlite3
import time
from collections import deque
from typing import Deque, Dict, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import access_gate

HEADER = "x-talk-token"
TOKEN_PREFIX = "/api/talk/token"          # making, listing and revoking: password session or API key only
TRANSCRIBE_PATH = "/api/voice/transcribe"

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
