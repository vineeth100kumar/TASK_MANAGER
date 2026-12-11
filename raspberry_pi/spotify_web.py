"""Spotify Web API for "play <name>": the user's own playlists, and search of all Spotify.

Soloist (spotify.py) plays a uri but has no library or search, so this module asks Spotify's Web API.
It needs a Spotify developer app (client id + secret, kept in the Spotify settings). "Connect library" signs
in with Authorization Code + PKCE (scope playlist-read-private, playlist-read-collaborative) and keeps only the
refresh token in the settings. Without that sign-in, search works with a client-credentials token.
Tokens are never logged. Blocking calls: run them with asyncio.to_thread.
"""

import base64
import difflib
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import spotify

log = logging.getLogger("sage.spotify_web")

AUTH = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPE = "playlist-read-private playlist-read-collaborative"
CALLBACK = "/api/spotify/web/callback"
NOT_SET_UP = "I need Spotify search set up in Settings > Bluetooth > Spotify."
NOT_SIGNED_IN = "Connect your Spotify library first, in Settings > Bluetooth > Spotify."
FUZZY = 0.8
STATE_TTL = 600.0

_pending: Dict[str, Tuple[str, str, float]] = {}   # state -> (verifier, redirect, when)
_cache: Dict[str, Any] = {"user": ("", 0.0), "app": ("", 0.0)}
_lock = threading.Lock()


def configured(settings: Optional[dict] = None) -> bool:
    s = settings or spotify.get_settings()
    return bool(s.get("webClientId") and s.get("webClientSecret"))


def connected(settings: Optional[dict] = None) -> bool:
    s = settings or spotify.get_settings()
    return bool(s.get("webClientId") and s.get("webRefresh"))


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(name or "").lower())).strip()


def pick_playlist(query: str, playlists: List[dict]) -> Optional[dict]:
    """The user's playlist for a spoken name: exact (case and punctuation blind), else the closest at >= 0.8. Pure."""
    q = norm(query)
    if not q:
        return None
    named = [(norm(p.get("name")), p) for p in playlists if p and p.get("uri") and p.get("name")]
    for n, p in named:
        if n == q:
            return p
    best, best_score = None, 0.0
    for n, p in named:
        score = difflib.SequenceMatcher(None, q, n).ratio()
        if score > best_score:
            best, best_score = p, score
    return best if best_score >= FUZZY else None


# --- Sign in (PKCE) ---

def _post_token(form: Dict[str, str], basic: Optional[Tuple[str, str]] = None) -> dict:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    req = urllib.request.Request(TOKEN, data=urllib.parse.urlencode(form).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Spotify refused the sign-in ({e.code}).") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise RuntimeError("Couldn't reach Spotify.") from None


def valid_redirect(uri: str) -> bool:
    return bool(re.fullmatch(r"https?://[^\s/?#]+" + re.escape(CALLBACK), str(uri or "")))


def login_url(redirect: str) -> str:
    """The Spotify page to send the browser to. The redirect must be registered in the developer app."""
    s = spotify.get_settings()
    if not s.get("webClientId"):
        raise ValueError("Save your Spotify client id first.")
    if not valid_redirect(redirect):
        raise ValueError("That redirect address doesn't look right.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v[2] > STATE_TTL]:
            _pending.pop(k, None)
        _pending[state] = (verifier, redirect, now)
    q = urllib.parse.urlencode({"client_id": s["webClientId"], "response_type": "code", "redirect_uri": redirect,
                                "scope": SCOPE, "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
    return f"{AUTH}?{q}"


def finish_login(code: str, state: str) -> None:
    """Trade the code for tokens and keep the refresh token in the settings."""
    with _lock:
        item = _pending.pop(state or "", None)
    if not item or time.time() - item[2] > STATE_TTL:
        raise RuntimeError("That sign-in ran out of time. Try Connect library again.")
    s = spotify.get_settings()
    out = _post_token({"grant_type": "authorization_code", "code": code, "redirect_uri": item[1],
                       "client_id": s.get("webClientId", ""), "code_verifier": item[0]})
    if not out.get("refresh_token"):
        raise RuntimeError("Spotify gave no refresh token.")
    spotify.save_settings({"webRefresh": out["refresh_token"]})
    _cache["user"] = (out.get("access_token", ""), time.time() + int(out.get("expires_in", 3600)) - 60)


def disconnect() -> None:
    spotify.save_settings({"webRefresh": ""})
    _cache["user"] = ("", 0.0)


# --- Tokens and calls ---

def _user_token(s: dict) -> str:
    tok, until = _cache["user"]
    if tok and time.time() < until:
        return tok
    if not connected(s):
        return ""
    try:
        out = _post_token({"grant_type": "refresh_token", "refresh_token": s["webRefresh"], "client_id": s["webClientId"]})
    except RuntimeError:
        return ""
    if out.get("refresh_token"):
        spotify.save_settings({"webRefresh": out["refresh_token"]})
    _cache["user"] = (out.get("access_token", ""), time.time() + int(out.get("expires_in", 3600)) - 60)
    return _cache["user"][0]


def _app_token(s: dict) -> str:
    tok, until = _cache["app"]
    if tok and time.time() < until:
        return tok
    if not configured(s):
        return ""
    try:
        out = _post_token({"grant_type": "client_credentials"}, basic=(s["webClientId"], s["webClientSecret"]))
    except RuntimeError:
        return ""
    _cache["app"] = (out.get("access_token", ""), time.time() + int(out.get("expires_in", 3600)) - 60)
    return _cache["app"][0]


def _get(path: str, token: str, params: Optional[dict] = None) -> dict:
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except (urllib.error.URLError, OSError, ValueError):
        return {}


def my_playlists(token: str) -> List[dict]:
    out: List[dict] = []
    for page in range(4):
        data = _get("/me/playlists", token, {"limit": 50, "offset": page * 50})
        items = [p for p in (data.get("items") or []) if p]
        out += [{"name": p.get("name"), "uri": p.get("uri")} for p in items]
        if len(items) < 50:
            break
    return out


def search_first(query: str, token: str) -> Optional[dict]:
    """The first playlist for the words; else an artist, album or track."""
    for kind in ("playlist", "artist", "album", "track"):
        data = _get("/search", token, {"q": query, "type": kind, "limit": 5})
        for it in ((data.get(kind + "s") or {}).get("items") or []):
            if it and it.get("uri") and it.get("name"):
                return {"name": it["name"], "uri": it["uri"]}
    return None


def find(query: str, own: bool = False) -> Tuple[Optional[dict], str]:
    """(match, problem). The user's own playlists first, then all of Spotify; with own, only the playlists."""
    s = spotify.get_settings()
    user = _user_token(s)
    if own:
        if not user:
            return None, NOT_SIGNED_IN
        hit = pick_playlist(query, my_playlists(user))
        return (hit, "") if hit else (None, f"I didn't find a playlist called {query} in your playlists.")
    token = user or _app_token(s)
    if not token:
        return None, NOT_SET_UP
    if user:
        hit = pick_playlist(query, my_playlists(user))
        if hit:
            return hit, ""
    hit = search_first(query, token)
    return (hit, "") if hit else (None, f"I couldn't find {query} on Spotify.")


def liked_uri() -> Tuple[str, str]:
    """(uri, problem) of the signed-in user's Liked Songs."""
    user = _user_token(spotify.get_settings())
    if not user:
        return "", NOT_SIGNED_IN
    me = _get("/me", user)
    return (f"spotify:user:{me['id']}:collection", "") if me.get("id") else ("", "I couldn't read your Spotify account.")
