import json
import os
import posixpath
import hmac
import html
import sqlite3
import data_dir  # noqa: F401  (first: picks the SD card or the safe fallback for SAGE_DB_PATH)
import sqlite_tuning  # noqa: F401  (every connection: synchronous=NORMAL, busy timeout)
import datetime
import asyncio
import logging
import time
import uuid
from pathlib import Path
import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
from urllib.parse import parse_qs, quote

import access_gate
import backup
import pi_stats
import db_writer
import claude_api
import placement
import logstore
import event_registry
import desk
import drop
import printing
import printdrop
import social
import industry
import brain
import brain_digest
import brain_tidy
import memory
import item_actions
import life_mode
import location
import phone_link
import recorder
import herald_journal
import plan_watch
import speaker
from day_sense import day_sense
import spotify
import spotify_web
import room_music
import quick_add
import markets
import passkeys
import prices
import radar
import radar_research
import sparks
import talk_api
import system_health
import diagnostics
import web_files
from web_files import WebFiles

app = FastAPI(title="Sage Database (SQLite Local-First Backup Node)")

# Every setting can come from the environment. On the Pi, systemd loads them
# from /etc/sage/sage.env (see deploy/). The defaults match how this server
# ran before, so an existing sage_sync.db keeps being used.
DB_PATH = os.getenv("SAGE_DB_PATH", "sage_sync.db")
# The quick actions write through item_actions; keep it on the same file.
item_actions.DB_PATH = DB_PATH
GOOGLE_SHEETS_URL = os.getenv(
    "SAGE_GAS_URL",
    "https://script.google.com/macros/s/AKfycbzZAbFXHcDt9ZfVvH9iJCLyy8AghHhGhEwZZnB6P9RSO0zjvgMcDxojKCm1-VQ1MNrg/exec",
)
# The key Apps Script expects (its SAGE_AUTH_KEY script property). Without it
# the backup web app is open to anyone who finds its address.
GAS_AUTH_KEY = os.getenv("SAGE_GAS_AUTH_KEY", "").strip()
# A request slower than this many milliseconds is also logged as "slow" (see
# record_requests and GET /api/logs/slow).
try:
    SLOW_MS = max(1, int(os.getenv("SAGE_SLOW_MS", "800")))
except ValueError:
    SLOW_MS = 800
# How often queued changes are copied to Apps Script, in seconds.
GAS_BACKUP_INTERVAL = int(os.getenv("SAGE_GAS_BACKUP_INTERVAL", "300"))
GAS_BACKUP_PAGE = 50
# While Google Sheets keeps refusing, try less often: 5, 10, 20, 40, then every 60 min.
GAS_BACKUP_MAX_WAIT = 3600


def backup_wait(failures: int) -> int:
    if failures <= 0:
        return GAS_BACKUP_INTERVAL
    return min(GAS_BACKUP_INTERVAL * 2 ** (failures - 1), max(GAS_BACKUP_MAX_WAIT, GAS_BACKUP_INTERVAL))
# The shared key every client sends as "Authorization: Bearer <key>". LUMO
# reads the same value from the same file. Empty means no key check, which is
# only safe when the server is not reachable from outside the Pi.
API_SECRET = os.getenv("API_SECRET", "").strip()
# The built web app (npm run build). Served at / when it exists.
DIST_DIR = Path(os.getenv("SAGE_DIST_DIR", str(Path(__file__).resolve().parent.parent / "dist")))
CORS_ORIGINS = [o.strip() for o in os.getenv("SAGE_CORS_ORIGINS", "*").split(",") if o.strip()]
# The tables the web app and LUMO sync. Anything else is refused, so a bad
# client can't create stray tables that then show up in /api/sync/all.
SYNC_TABLES = {
    "workItems", "projects", "areas", "goals", "habits", "notes",
    "comments", "subtasks", "activities", "boards",
    # Radar's research (radar_research.py): one dossier per run, three ideas each.
    "dossiers", "ideas",
    # Thought maps: each map is a note (kind "map"), one record per thought.
    "thoughts",
}
SYNC_OPERATIONS = {"save", "patch", "delete"}
LEDGER_DAYS = 90

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=CORS_ORIGINS != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Content-Length", "Accept-Ranges"],   # a page on another address must read them to fetch a video in slices
)


def key_matches(candidate: Optional[str]) -> bool:
    return bool(candidate) and hmac.compare_digest(candidate.encode(), API_SECRET.encode())


def logged_in(request) -> bool:
    """A browser that typed the password (see access_gate.py) counts as
    holding the key, so the web app works on a new device without it."""
    return access_gate.enabled and access_gate.session_valid(request.cookies.get(access_gate.COOKIE_NAME))


def is_pi_itself(request) -> bool:
    """A request made on the Pi itself (its own browser), not through the tunnel,
    which adds a forwarding header, or from another device."""
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1") and not (request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for"))


API_SECRET_PATH = "/api/settings/api-secret"


def request_key(request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-sage-key", "")


@app.middleware("http")
async def require_api_key(request, call_next):
    """
    Every /api/ route needs the key once API_SECRET is set. CORS preflights
    carry no headers, so they pass through, and /api/health stays open so
    install scripts and monitors can check the server is up.
    """
    path = request.url.path
    if path == API_SECRET_PATH and is_pi_itself(request):
        return await call_next(request)  # the Pi's own screen may read its key
    if path.startswith("/api/claude/") and request.method != "OPTIONS":
        # Claude's own routes take only Claude's token, and are off without one.
        if not claude_api.token_matches(request_key(request)):
            return JSONResponse({"success": False, "error": "Missing or wrong Claude token"}, status_code=401)
        return await call_next(request)
    if (
        API_SECRET
        and path.startswith("/api/")
        and path != "/api/health"
        and path not in WEBAUTHN_OPEN_PATHS
        and request.method != "OPTIONS"
        and not logged_in(request)
    ):
        # The /events page sets a short-lived cookie so its EventSource stream
        # (which can't carry custom headers) and its fetch() calls pass auth.
        if path.startswith("/api/registry") and key_matches(request.cookies.get("sage_events_key", "")):
            return await call_next(request)
        if not key_matches(request_key(request)) and not claude_may(request) and not talk_api.may(request):
            body = {"success": False, "error": "Missing or wrong Sage API key"}
            if path == "/api/voice":      # the Siri shortcut speaks `say`, so a wrong key is heard instead of silent
                body["say"] = "Sage didn't accept the key. Check the Authorization header in the shortcut."
            return JSONResponse(body, status_code=401)
    return await call_next(request)


def claude_may(request) -> bool:
    """Claude's token (claude_api.py) opens the data and the web app, nothing else."""
    return claude_api.token_matches(request_key(request)) and claude_api.allows(request.method, request.url.path)


# --- Password gate (see access_gate.py) ---
# Off until SAGE_ACCESS_PASSWORD_HASH is set. Then browsers need the login
# cookie from /login, and LUMO and scripts get through with the API key alone.
# The cookie also stands in for the key, so the password is all a browser needs.
# Icons stay public so the login page and home-screen installs can show them.
GATE_OPEN_PATHS = {
    "/login", "/logout", "/api/health",
    "/favicon.ico", "/favicon-32.png", "/apple-touch-icon.png",
    "/icon-192.png", "/icon-512.png", "/manifest.webmanifest",
    "/logo-light.png", "/logo-dark.png",
    # The service worker that shows notifications. It holds no data, and
    # browsers fetch updates to it without always sending the login cookie.
    "/sw.js",
    # Spotify sends the browser back here after "Connect library". It does nothing without the
    # one-time state made by the (signed-in) login route (spotify_web.py).
    "/api/spotify/web/callback",
}

# The Talk app's page, manifest and icons (the page holds no data).
TALK_OPEN_PATHS = {"/talk", "/talk/", "/talk/index.html", "/talk.webmanifest", "/talk-192.png", "/talk-512.png"}

# Trusted-device login (passkeys.py) must work before there is a session: an
# unlogged-in browser asks whether a passkey is set, gets a challenge, and logs
# in with it. These three are open; making and managing passkeys still needs a
# password session (they live under /api/webauthn/ but aren't listed here).
WEBAUTHN_OPEN_PATHS = {
    "/api/webauthn/status",
    "/api/webauthn/auth/begin",
    "/api/webauthn/auth/complete",
}


OAUTH_PATHS = {"/register", "/authorize", "/token", "/oauth/register", "/oauth/authorize", "/oauth/token"}


def open_asset(method: str, path: str, raw_path: bytes = b"") -> bool:
    """GET/HEAD of a plain /assets/ file. A path with dot-dot, a percent escape
    or a backslash is refused here, and the match is on the normalised path."""
    # The server decodes the path, so the raw one (still with its percent escapes) is checked too.
    raw = (raw_path or b"").split(b"?")[0].decode("latin-1")
    if method not in ("GET", "HEAD") or any(".." in p or "%" in p or "\\" in p for p in (path, raw)):
        return False
    return posixpath.normpath(path).startswith("/assets/")


@app.middleware("http")
async def require_login(request, call_next):
    path = request.url.path
    if path.startswith("/.well-known/") or path in OAUTH_PATHS:
        # Sage's connector (MCP) address needs no sign-in: its secret is in the
        # URL. A client (Claude, ChatGPT) probes these paths to see whether it
        # must do OAuth; without this they got a redirect to the HTML login
        # page and the client reported "couldn't register with the sign-in
        # service". A plain JSON 404 says: no OAuth here, just use the URL.
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if (
        not access_gate.enabled
        or request.method == "OPTIONS"
        or path in GATE_OPEN_PATHS
        or path in WEBAUTHN_OPEN_PATHS
        # The MCP address carries its own token and checks it (claude_api.py).
        or path.startswith("/mcp/")
        or path.startswith("/api/claude/")
        # Drop's share links (drop.py) are public by design, and sandboxed.
        or path.startswith(drop.PREFIX)
        # Finished post images (posts.py) check the cookie, the key or their
        # own signed token in the route, so a refused <img> gets a plain 401
        # instead of a redirect to the login page.
        or path.startswith(posts.MEDIA_PREFIX)
        or path.startswith(reels.MEDIA_PREFIX)
        or (API_SECRET and key_matches(request_key(request)))
        or claude_may(request)
        or talk_api.may(request)
        # The Talk app (talk_api.py) opens with no password: its page holds no
        # data, and its API calls carry the Talk token.
        or path in TALK_OPEN_PATHS
        # The built scripts, styles and fonts (no data): the Talk page and the
        # login page load them before anyone is signed in. That is also why a
        # build must never carry VITE_PI_API_KEY (vite.config.ts refuses to).
        or open_asset(request.method, path, request.scope.get("raw_path"))
    ):
        return await call_next(request)
    if logged_in(request):
        # A signed-in device opens the app straight from its session cookie,
        # with no detour through /login. That detour — a full page redirect
        # over the tunnel on every open — was what made opening slow and
        # sometimes blank. Data calls and assets pass the same way.
        if not access_gate.is_page_load(request) or not access_gate.ASK_EVERY_OPEN:
            return await call_next(request)
        # Strict mode (SAGE_ASK_EVERY_OPEN): each open spends a one-time ticket,
        # so a reload or a new tab asks for the password again.
        if access_gate.spend_open_ticket(request.cookies.get(access_gate.OPEN_COOKIE)):
            # The page must not be kept for the back button or reused from the
            # browser's cache, and must come back whole: a "304 Not Modified"
            # here would spend the ticket on an empty answer, and with no-store
            # the browser would have no copy to fall back on, showing a blank
            # white page.
            request.scope["headers"] = [(k, v) for k, v in request.scope["headers"]
                                        if k not in (b"if-none-match", b"if-modified-since")]
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.delete_cookie(access_gate.OPEN_COOKIE)
            return response
    if path.startswith("/api/"):
        return JSONResponse({"success": False, "error": "Log in to Sage first"}, status_code=401)
    target = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target)}", status_code=303)


# Registered last, so it wraps the others: Sage's own record of every request,
# the slow ones, and anything that throws. Only /api/ and /mcp/ routes, so the
# static web app's asset fetches don't fill the log. See logstore.py.
@app.middleware("http")
async def record_requests(request, call_next):
    path = request.url.path
    media = path.startswith(reels.MEDIA_PREFIX)   # finished reel videos: only the failed or slow ones are worth a line
    watched = path.startswith("/api/") or path.startswith("/mcp/") or media
    if not watched or request.method == "OPTIONS":
        return await call_next(request)
    # A short id on every watched request: it is in the log line and in the
    # X-Request-Id response header, so a slow page in the browser's Network tab
    # can be matched to its line in the log.
    rid = uuid.uuid4().hex[:8]
    diagnostics.request_begin()
    started = asyncio.get_event_loop().time()
    try:
        response = await call_next(request)
    except Exception as e:
        ms = int((asyncio.get_event_loop().time() - started) * 1000)
        diagnostics.request_end(path, ms, 0)
        logstore.error("request", f"{request.method} {path} failed after {ms}ms: {e!r} [{rid}]")
        raise
    ms = int((asyncio.get_event_loop().time() - started) * 1000)
    status = response.status_code
    diagnostics.request_end(path, ms, status)
    response.headers["X-Request-Id"] = rid
    # /api/health is a liveness ping (install scripts, monitors, and the
    # diagnostics self-probe) — counted above, but kept out of the log so it
    # doesn't bury the real requests.
    if path != "/api/health" and not (media and status < 400 and ms < SLOW_MS):
        level = "error" if status >= 500 else "warn" if status >= 400 else "info"
        logstore.log(level, "request", f"{request.method} {path} -> {status} ({ms}ms) [{rid}]")
        if ms >= SLOW_MS:
            logstore.warn("slow", f"{request.method} {path} -> {status} took {ms}ms (limit {SLOW_MS}ms) [{rid}]")
    return response


def login_page(next_path: str, message: str = "") -> str:
    fonts = sorted((DIST_DIR / "assets").glob("inter-latin-wght-normal-*.woff2"))
    return access_gate.login_page(next_path, message, f"/assets/{fonts[0].name}" if fonts else "")


@app.get("/login", include_in_schema=False)
def login_form(next: str = "/"):
    return HTMLResponse(login_page(access_gate.safe_next(next)))


@app.post("/login", include_in_schema=False)
async def login(request: Request):
    form = parse_qs((await request.body()).decode(errors="replace"))
    password = (form.get("password") or [""])[0]
    next_path = access_gate.safe_next((form.get("next") or ["/"])[0])
    if not access_gate.enabled:
        return RedirectResponse(next_path, status_code=303)
    ip = access_gate.client_ip(request)
    # Each browser has its own id, so one device's wrong tries don't lock the others.
    device = request.cookies.get(access_gate.DEVICE_COOKIE, "")[:40]
    new_device = not device
    device = device or access_gate.new_device_id()

    def with_device(response):
        if new_device:
            response.set_cookie(access_gate.DEVICE_COOKIE, device, max_age=365 * 86400, httponly=True,
                                secure=access_gate.is_https(request), samesite="lax")
        return response

    wait = access_gate.locked_for(ip, device)
    if wait:
        minutes = max(1, round(wait / 60))
        page = login_page(next_path, f"Too many wrong tries. Try again in {minutes} min.")
        return with_device(HTMLResponse(page, status_code=429))
    if not access_gate.verify_password(password):
        access_gate.record_failure(ip, device)
        print(f"Wrong Sage password from {ip}")
        logstore.warn("auth", f"Wrong Sage password from {ip}")
        return with_device(HTMLResponse(login_page(next_path, "Wrong password."), status_code=401))
    access_gate.clear_failures(ip, device)
    response = with_device(RedirectResponse(next_path, status_code=303))
    response.set_cookie(
        access_gate.COOKIE_NAME,
        access_gate.new_session(),
        max_age=access_gate.SESSION_DAYS * 86400,
        httponly=True,
        secure=access_gate.is_https(request),
        samesite="lax",
    )
    response.set_cookie(
        access_gate.OPEN_COOKIE,
        access_gate.new_open_ticket(),
        max_age=access_gate.OPEN_SECONDS,
        httponly=True,
        secure=access_gate.is_https(request),
        samesite="lax",
    )
    return response


@app.post("/api/unlock", include_in_schema=False)
async def unlock(request: Request):
    """Checks the password again for a locked part of the app (Notes), with
    the same wrong-try limits as /login."""
    if not access_gate.enabled:
        return {"success": True, "enabled": False}
    try:
        body = await request.json()
    except Exception:
        body = {}
    password = str(body.get("password", "")) if isinstance(body, dict) else ""
    ip = access_gate.client_ip(request)
    device = request.cookies.get(access_gate.DEVICE_COOKIE, "")[:40]
    wait = access_gate.locked_for(ip, device)
    if wait:
        minutes = max(1, round(wait / 60))
        return JSONResponse({"success": False, "error": f"Too many wrong tries. Try again in {minutes} min."}, status_code=429)
    if not access_gate.verify_password(password):
        access_gate.record_failure(ip, device)
        print(f"Wrong Sage password (unlock) from {ip}")
        logstore.warn("auth", f"Wrong Sage password (unlock) from {ip}")
        return JSONResponse({"success": False, "error": "Wrong password."}, status_code=401)
    access_gate.clear_failures(ip, device)
    return {"success": True, "enabled": True}


@app.get("/logout", include_in_schema=False)
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(access_gate.COOKIE_NAME)
    return response


def _issue_session(response, request):
    """Hand a browser the same login + one-page-load cookies that typing the
    password does, so a passkey login lands in exactly the same place."""
    secure = access_gate.is_https(request)
    response.set_cookie(
        access_gate.COOKIE_NAME, access_gate.new_session(),
        max_age=access_gate.SESSION_DAYS * 86400, httponly=True, secure=secure, samesite="lax",
    )
    response.set_cookie(
        access_gate.OPEN_COOKIE, access_gate.new_open_ticket(),
        max_age=access_gate.OPEN_SECONDS, httponly=True, secure=secure, samesite="lax",
    )
    return response


# --- Trusted devices (passkeys.py) ---
# Face ID / Touch ID / Windows Hello instead of the password. Making a passkey
# needs a password session; logging in with one does not (that is the point).
@app.get("/api/webauthn/status", include_in_schema=False)
async def webauthn_status(request: Request):
    return passkeys.status(request, access_gate.enabled)


@app.post("/api/webauthn/register/begin", include_in_schema=False)
async def webauthn_register_begin(request: Request):
    if not passkeys.AVAILABLE:
        return JSONResponse({"success": False, "error": "Trusted devices aren't set up on this Pi yet."}, status_code=503)
    if not access_gate.enabled:
        return JSONResponse({"success": False, "error": "Set a Sage password first; a trusted device unlocks it."}, status_code=400)
    return HTMLResponse(passkeys.registration_options(request), media_type="application/json")


@app.post("/api/webauthn/register/complete", include_in_schema=False)
async def webauthn_register_complete(request: Request):
    if not passkeys.AVAILABLE or not access_gate.enabled:
        return JSONResponse({"success": False, "error": "Trusted devices aren't available."}, status_code=400)
    body = await request.json()
    try:
        result = passkeys.verify_registration(
            request,
            json.dumps(body.get("credential")),
            str(body.get("session") or ""),
            str(body.get("name") or ""),
        )
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc) or "Couldn't trust this device."}, status_code=400)
    return {"success": True, "device": result}


@app.post("/api/webauthn/auth/begin", include_in_schema=False)
async def webauthn_auth_begin(request: Request):
    if not passkeys.AVAILABLE or not access_gate.enabled:
        return JSONResponse({"success": False, "error": "No trusted devices."}, status_code=400)
    ip = access_gate.client_ip(request)
    device = request.cookies.get(access_gate.DEVICE_COOKIE, "")[:40]
    if access_gate.locked_for(ip, device):
        return JSONResponse({"success": False, "error": "Too many tries. Use your password for now."}, status_code=429)
    options = passkeys.authentication_options(request)
    if options is None:
        return JSONResponse({"success": False, "error": "No trusted devices."}, status_code=400)
    return HTMLResponse(options, media_type="application/json")


@app.post("/api/webauthn/auth/complete", include_in_schema=False)
async def webauthn_auth_complete(request: Request):
    if not passkeys.AVAILABLE or not access_gate.enabled:
        return JSONResponse({"success": False, "error": "No trusted devices."}, status_code=400)
    ip = access_gate.client_ip(request)
    device = request.cookies.get(access_gate.DEVICE_COOKIE, "")[:40]
    if access_gate.locked_for(ip, device):
        return JSONResponse({"success": False, "error": "Too many tries. Use your password for now."}, status_code=429)
    body = await request.json()
    try:
        ok = passkeys.verify_authentication(
            request, json.dumps(body.get("credential")), str(body.get("session") or "")
        )
    except Exception as exc:
        # A failed passkey counts against the same limits as a wrong password.
        access_gate.record_failure(ip, device)
        print(f"Passkey login failed from {ip}: {exc}")
        return JSONResponse({"success": False, "error": str(exc) or "That didn't work."}, status_code=401)
    if not ok:
        access_gate.record_failure(ip, device)
        return JSONResponse({"success": False, "error": "That didn't work."}, status_code=401)
    access_gate.clear_failures(ip, device)
    return _issue_session(JSONResponse({"success": True}), request)


@app.get("/api/webauthn/devices", include_in_schema=False)
async def webauthn_devices():
    return {"success": True, "devices": passkeys.list_devices() if passkeys.AVAILABLE else [], "available": passkeys.AVAILABLE}


@app.post("/api/webauthn/devices/rename", include_in_schema=False)
async def webauthn_device_rename(request: Request):
    body = await request.json()
    ok = passkeys.AVAILABLE and passkeys.rename(str(body.get("id") or ""), str(body.get("name") or ""))
    return {"success": bool(ok)}


@app.post("/api/webauthn/devices/revoke", include_in_schema=False)
async def webauthn_device_revoke(request: Request):
    body = await request.json()
    if body.get("all"):
        removed = passkeys.revoke_all() if passkeys.AVAILABLE else 0
        return {"success": True, "removed": removed}
    ok = passkeys.AVAILABLE and passkeys.revoke(str(body.get("id") or ""))
    return {"success": bool(ok)}


# --- Live event stream (/ws) ---
# Clients connect, send {"type": "auth", "token": "<key>"} as the first frame,
# then receive one {"type": "SYNC_APPLIED", ...} message per applied batch so
# they can pull changes straight away instead of waiting for their next poll.
class EventHub:
    def __init__(self):
        self.sockets: set = set()
        # In-process listeners (the desk clock) get every event too.
        self.listeners: list = []

    async def broadcast(self, event: dict) -> None:
        message = json.dumps(event)
        sockets = list(self.sockets)
        # All at once, each with a limit: a browser that vanished (phone left
        # Wi-Fi) can leave a socket whose send never finishes, and one such
        # socket used to hold up every worker that broadcasts.
        results = await asyncio.gather(
            *(asyncio.wait_for(socket.send_text(message), SOCKET_SEND_TIMEOUT) for socket in sockets),
            return_exceptions=True)
        for socket, result in zip(sockets, results):
            if isinstance(result, BaseException):
                self.sockets.discard(socket)
                _keep(asyncio.ensure_future(_close_quietly(socket)))  # the page reconnects on close
        for listener in list(self.listeners):
            try:
                listener(event)
            except Exception as e:
                print(f"Event listener failed: {e}")
                logstore.error("sync", f"Event listener failed: {e}")


SOCKET_SEND_TIMEOUT = float(os.getenv("SAGE_SOCKET_SEND_TIMEOUT", "5"))
_closing: set = set()  # asyncio only holds tasks weakly


def _keep(task) -> None:
    _closing.add(task)
    task.add_done_callback(_closing.discard)


async def _close_quietly(socket) -> None:
    try:
        await asyncio.wait_for(socket.close(), SOCKET_SEND_TIMEOUT)
    except Exception:
        pass


events = EventHub()


@app.websocket("/ws")
async def event_stream(socket: WebSocket):
    await socket.accept()
    # Middleware doesn't see websockets, so the login cookie is checked here.
    # Without it, the auth frame's key is the only way in.
    if logged_in(socket):
        pass
    elif API_SECRET:
        try:
            first = json.loads(await asyncio.wait_for(socket.receive_text(), timeout=10))
        except Exception:
            await socket.close(code=4401)
            return
        if not (isinstance(first, dict) and first.get("type") == "auth" and key_matches(first.get("token"))):
            await socket.close(code=4401)
            return
    elif access_gate.enabled:
        await socket.close(code=4401)
        return
    events.sockets.add(socket)
    await socket.send_text(json.dumps({"type": "AUTH_OK"}))
    try:
        while True:
            await socket.receive_text()  # clients may ping; nothing else is expected
    except WebSocketDisconnect:
        pass
    finally:
        events.sockets.discard(socket)

def init_db():
    conn = sqlite3.connect(DB_PATH)
    # WAL lets readers carry on while one writer saves. Without it every save
    # (a post's progress, a sync, the notifier) blocked every read for up to
    # 5 s and the logs filled with "database is locked". The mode is stored
    # in the file, so setting it once here covers every connection.
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            logstore.warn("db", f"SQLite stayed in {mode} mode instead of WAL; saves may block reads")
    except sqlite3.Error as e:
        logstore.warn("db", f"Couldn't switch SQLite to WAL: {e}")
    cursor = conn.cursor()
    # Document Store Table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS entities (
            table_name TEXT,
            entity_id TEXT,
            revision INTEGER,
            payload TEXT,
            deleted INTEGER DEFAULT 0,
            PRIMARY KEY (table_name, entity_id)
        )
    ''')
    # Idempotency Ledger
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS sync_operations (
            operation_id TEXT PRIMARY KEY,
            client_id TEXT,
            entity_type TEXT,
            entity_id TEXT,
            operation TEXT,
            processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # Metadata (Server Revision)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    
    # Unsynced Batches for Google Sheets Backup Queue
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS unsynced_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payload TEXT
        )
    ''')
    
    # server_revision records which server revision last changed a row, so
    # /api/sync/changes can answer "what changed since revision N" correctly.
    # The per-entity `revision` is the client's version counter and runs on a
    # different scale, so comparing it with the server revision missed new
    # rows written by other clients.
    cursor.execute("PRAGMA table_info(entities)")
    if "server_revision" not in {row[1] for row in cursor.fetchall()}:
        cursor.execute("ALTER TABLE entities ADD COLUMN server_revision INTEGER")

    # Initialize Server Revision if not exists
    cursor.execute("INSERT OR IGNORE INTO metadata (key, value) VALUES ('serverRevision', '1')")
    # The op ledger only has to outlive retries; trim it so it doesn't grow forever.
    cursor.execute(f"DELETE FROM sync_operations WHERE processed_at < datetime('now', '-{LEDGER_DAYS} days')")
    conn.commit()
    conn.close()

init_db()

# --- Pydantic Models ---
class SyncOperation(BaseModel):
    operationId: str
    clientId: Optional[str] = ""
    entityType: str
    entityId: str
    operation: str  # 'save', 'patch', 'delete'
    revision: Optional[int] = 1
    payload: Optional[Dict[str, Any]] = None

class ProcessOperationsRequest(BaseModel):
    action: str = "processOperations"
    operations: List[SyncOperation]

# --- DB Helpers ---
def get_server_revision(cursor):
    cursor.execute("SELECT value FROM metadata WHERE key = 'serverRevision'")
    row = cursor.fetchone()
    return int(row[0]) if row else 1

def increment_server_revision(cursor):
    return item_actions.next_revision(cursor)

# --- Periodic Backup Worker: Forward to Google Sheets ---
async def google_sheets_backup_worker():
    """
    Runs in the background. Every GAS_BACKUP_INTERVAL seconds, sends queued
    sync batches to Apps Script in order, stopping at the first failure so
    nothing is applied out of order.
    """
    failures = 0
    while True:
        system_health.beat(GAS_BACKUP_MAX_WAIT)
        failed, rows = False, []
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            # A few at a time: while Google Sheets refuses the first one, the
            # queue grows, and reading all of it every round cost the Pi memory
            # and time for batches that were never going to be sent.
            cursor.execute("SELECT id, payload FROM unsynced_batches ORDER BY id ASC LIMIT ?", (GAS_BACKUP_PAGE,))
            rows = cursor.fetchall()

            if rows:
                print(f"Backing up {len(rows)} batches to Google Sheets...")
                # Apps Script answers every call with a 302 to
                # script.googleusercontent.com, where the JSON reply lives.
                async with httpx.AsyncClient(follow_redirects=True) as client:
                    for row_id, payload_str in rows:
                        resp = await client.post(
                            GOOGLE_SHEETS_URL,
                            params={"authKey": GAS_AUTH_KEY} if GAS_AUTH_KEY else None,
                            content=payload_str,
                            headers={"Content-Type": "text/plain;charset=utf-8"},
                            timeout=30.0
                        )
                        try:
                            reply = resp.json()
                            ok = resp.status_code == 200 and bool(reply.get('success'))
                        except ValueError:
                            reply, ok = {}, False
                        if not ok:
                            print(f"Google Sheets backup failed (HTTP {resp.status_code}): {resp.text[:200]}")
                            logstore.error("backup", f"Google Sheets backup failed (HTTP {resp.status_code}): {resp.text[:200]}")
                            failed = True
                            break
                        # A batch can succeed overall while some changes in it were
                        # refused. Say so rather than dropping them silently.
                        refused = [r for r in reply.get('results', []) if isinstance(r, dict) and r.get('status') == 'rejected']
                        if refused:
                            print(f"Google Sheets backup: {len(refused)} change(s) in batch {row_id} were rejected: {refused[:3]}")
                            logstore.warn("backup", f"{len(refused)} change(s) in batch {row_id} were rejected by Google Sheets: {refused[:3]}")
                        await db_writer.get(DB_PATH).write(
                            lambda c, row_id=row_id: c.execute("DELETE FROM unsynced_batches WHERE id = ?", (row_id,)))
            conn.close()
        except Exception as e:
            print(f"Backup worker error: {e}")
            logstore.error("backup", f"Backup worker error: {e}")
            failed = True

        failures = failures + 1 if failed else 0
        more = not failed and len(rows) == GAS_BACKUP_PAGE
        await asyncio.sleep(1 if more else backup_wait(failures))

# The event loop only holds weak references to tasks, so one nobody keeps can
# be garbage collected mid-await (the desk clock's port closed that way).
_background_tasks: set = set()


def _background(coro) -> None:
    name = system_health.worker_name(coro)
    task = asyncio.create_task(coro, name=name)  # system_health.beat() finds its worker by this name
    _background_tasks.add(task)
    system_health.worker_started(name)

    def done(t: asyncio.Task) -> None:
        _background_tasks.discard(t)
        system_health.worker_stopped(name, None if t.cancelled() else t.exception())

    task.add_done_callback(done)


class _LogStoreHandler(logging.Handler):
    """Routes Python's own logging (uvicorn errors, tracebacks, library
    warnings) into Sage's log store, so the connector sees them too."""

    _LEVELS = {logging.ERROR: "error", logging.CRITICAL: "error", logging.WARNING: "warn"}

    def emit(self, record):
        try:
            level = self._LEVELS.get(record.levelno, "info")
            logstore.log(level, record.name.split(".")[0] or "log", self.format(record))
        except Exception:
            pass


@app.on_event("startup")
async def startup_event():
    # Capture warnings and errors from the framework and libraries.
    handler = _LogStoreHandler(level=logging.WARNING)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger("uvicorn.error").addHandler(handler)
    logstore.info("server", "Sage server started")
    event_registry.event(
        "startup",
        "Sage server started",
        source="server",
        data={"pid": os.getpid(), "dataDir": str(Path(os.getenv("SAGE_DB_PATH", "sage_sync.db")).resolve().parent)},
    )
    # The one thread that does database writes (see db_writer.py).
    db_writer.connect(DB_PATH)
    if access_gate.enabled:
        print("Password gate is on: browsers must log in at /login.")
    if not API_SECRET:
        print("WARNING: API_SECRET is not set, so anyone who can reach this server can read and change your data.")
        logstore.warn("server", "API_SECRET is not set; the server is open to anyone who can reach it.")
    _background(google_sheets_backup_worker())
    _background(notifier.scheduler())
    _background(content_schedule.run())
    _background(content_archive.run())   # weekly zip of posted outputs (content_archive.py)
    _background(uptime.run())
    _background(diagnostics.run())
    _background(backup.scheduler(lambda: datetime.datetime.now(notifier._tz(notifier.get_prefs()))))
    _background(brain_digest.run(lambda: datetime.datetime.now(notifier._tz(notifier.get_prefs()))))  # nightly facts into memory (SAGE_BRAIN only)
    _background(phone_link.link.run(events.broadcast))
    _background(life_mode.run(events.broadcast))
    _background(speaker.speaker.run(events.broadcast, phone_link.link))
    _background(spotify.connect.run(events.broadcast, speaker.speaker))
    brain_tidy.attach(asyncio.get_running_loop(), events.broadcast)  # tidied titles reach open pages
    room_music.room.attach(asyncio.get_running_loop(), spotify.connect, speaker.speaker, spotify.get_settings)
    _background(drop.run())
    _background(social.run())
    if desk.ENABLED:
        from desk import run as desk_run
        _background(desk_run.run(lambda: datetime.datetime.now(notifier._tz(notifier.get_prefs())), events, phone_link.link))
    if radar.ENABLED:
        _background(radar.collector.run(events.broadcast))
        _background(markets.collector.run())
        _background(sparks.run())


@app.on_event("shutdown")
def shutdown_event():
    event_registry.event("shutdown", "Sage server stopping", source="server")
    event_registry.stop()
    db_writer.stop()
    # Marks this stop as on purpose, for the "Sage is back up" email.
    try:
        uptime.on_stop()
    except Exception as e:
        print(f"Couldn't record the shutdown: {e}")


@app.get("/api/health/services")
def health_services():
    """Every background worker with a status (ok, stale, running, stopped, down),
    plus the database writer. Needs the key like the rest of /api/ (the plain
    /api/health stays open as a liveness ping)."""
    rows = system_health.service_rows()
    w = db_writer.writer
    writer = {"running": w.running, "waiting": w.waiting, "done": w.done, "failed": w.failed} if w else None
    bad = [r["name"] for r in rows if r["status"] in ("down", "stale")]
    if writer and not writer["running"]:
        bad.append("db_writer")
    return {
        "success": True,
        "checkedAt": system_health._iso(time.time()),
        "ok": not bad,
        "unhealthy": bad,
        "services": rows,
        "dbWriter": writer,
        "uptimeMinutes": int((time.time() - system_health.STARTED) // 60),
        "commit": system_health.COMMIT,
    }


@app.get("/api/health")
def health():
    return {"success": True, "auth": bool(API_SECRET), "passwordGate": access_gate.enabled, "webApp": (DIST_DIR / "index.html").is_file()}


# --- API Endpoints ---

def _rows_by_table(rows):
    out: Dict[str, list] = {}
    for table_name, payload_str in rows:
        out.setdefault(table_name, []).append(json.loads(payload_str))
    return out


def _deleted_ids(cursor, since: int = 0) -> Dict[str, list]:
    """Ids removed on the server after revision `since`, by table, so clients
    can drop their copies. Deleted rows stay in the table as markers."""
    cursor.execute(
        "SELECT table_name, entity_id FROM entities WHERE deleted = 1 AND COALESCE(server_revision, 0) > ?",
        (since,),
    )
    out: Dict[str, list] = {}
    for table_name, entity_id in cursor.fetchall():
        out.setdefault(table_name, []).append(entity_id)
    return out


@app.get("/api/sync/all")
def get_all_data(request: Request):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    server_rev = get_server_revision(cursor)
    cursor.execute("SELECT table_name, payload FROM entities WHERE deleted = 0")
    data = _rows_by_table(cursor.fetchall())
    deleted = _deleted_ids(cursor)
    conn.close()
    # Every opening of the app pulls this whole copy (megabytes of JSON), so it
    # travels gzipped to browsers that take it: about a tenth of the size.
    return web_files.json_maybe_gzip(request, {
        "success": True,
        "schemaVersion": 5,
        "serverRevision": server_rev,
        "data": data,
        "deleted": deleted,
    })

@app.get("/api/sync/changes")
def get_changes_since(sinceRevision: int = 0):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    server_rev = get_server_revision(cursor)
    cursor.execute(
        "SELECT table_name, payload FROM entities WHERE COALESCE(server_revision, revision) > ? AND deleted = 0",
        (sinceRevision,),
    )
    changes = _rows_by_table(cursor.fetchall())
    deleted = _deleted_ids(cursor, sinceRevision)
    conn.close()
    return {
        "success": True,
        "sinceRevision": sinceRevision,
        "serverRevision": server_rev,
        "changes": changes,
        "deleted": deleted,
    }


def _parse_time(value) -> Optional[datetime.datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.timezone.utc)


def _is_older(incoming: Dict[str, Any], existing: Dict[str, Any]) -> bool:
    """True when the incoming copy was last edited before the one stored here,
    e.g. a device that was offline sending an edit made before a newer one
    from another device. Records without updatedAt are never treated as older."""
    new_time, old_time = _parse_time(incoming.get("updatedAt")), _parse_time(existing.get("updatedAt"))
    return bool(new_time and old_time and new_time < old_time)


@app.post("/api/sync/operations")
async def process_operations(request: Request):
    try:
        req_dict = json.loads(await request.body())
        req = ProcessOperationsRequest(**req_dict)
    except (ValueError, TypeError) as e:
        return JSONResponse({"success": False, "error": f"Bad sync request: {e}"}, status_code=400)
    return await apply_operations(req, req_dict.get("clientId", ""))


async def apply_operations(req: ProcessOperationsRequest, client_id: str = "") -> dict:
    """Apply a batch of sync operations, queue them for the backup and tell
    every client. The web app and Claude's API (claude_api.py) both write here."""
    op_results = []
    new_items = []  # work items this batch created, for brain_tidy
    applied_ops = []
    new_server_rev = None
    try:
        event_registry.event(
            "sync.batch",
            f"sync batch of {len(req.operations)} op(s) from {client_id or 'client'}",
            source="sync",
            actor=client_id or None,
            data={"count": len(req.operations)},
        )
    except Exception:
        pass

    def apply_batch(conn):
        # Runs on the database writer thread (db_writer.py), which commits when
        # this returns and rolls back if it raises, so the batch is one
        # transaction and the event loop is never held by the commit.
        nonlocal new_server_rev
        cursor = conn.cursor()

        def next_rev():
            # Only a batch that changes something moves the revision, so a retried
            # batch doesn't make every device pull again.
            nonlocal new_server_rev
            if new_server_rev is None:
                new_server_rev = increment_server_revision(cursor)
            return new_server_rev

        cursor.execute("BEGIN TRANSACTION")

        ids = [op.operationId for op in req.operations if op.operationId]
        processed_ops = set()
        if ids:
            marks = ",".join("?" * len(ids))
            cursor.execute(f"SELECT operation_id FROM sync_operations WHERE operation_id IN ({marks})", ids)
            processed_ops = {row[0] for row in cursor.fetchall()}

        # Operations are applied in the order sent, which is the order they were made.
        for op in req.operations:
            if not op.operationId:
                op_results.append({"operationId": "unknown", "status": "rejected", "reason": "Missing operationId"})
                continue
            if op.operationId in processed_ops:
                op_results.append({"operationId": op.operationId, "status": "applied", "idempotent": True})
                continue
            if op.entityType not in SYNC_TABLES:
                op_results.append({"operationId": op.operationId, "status": "rejected", "reason": f"Unknown table {op.entityType}"})
                continue
            if op.operation not in SYNC_OPERATIONS:
                op_results.append({"operationId": op.operationId, "status": "rejected", "reason": f"Unknown operation {op.operation}"})
                continue

            table = op.entityType
            cursor.execute(
                "SELECT payload, revision, deleted FROM entities WHERE table_name = ? AND entity_id = ?",
                (table, op.entityId),
            )
            existing = cursor.fetchone()
            result = {"operationId": op.operationId, "status": "applied"}

            if op.operation in ("save", "patch"):
                if existing and existing[2]:
                    # Deleted on another device: an edit made before that must not bring it back.
                    result = {"operationId": op.operationId, "status": "deleted", "reason": "Deleted on another device"}
                elif existing and _is_older(op.payload or {}, json.loads(existing[0])):
                    result = {
                        "operationId": op.operationId,
                        "status": "stale",
                        "reason": "A newer copy was saved from another device",
                        "currentRecord": json.loads(existing[0]),
                    }
                elif existing:
                    merged = {**json.loads(existing[0]), **(op.payload or {})}
                    merged["id"] = op.entityId
                    new_rev = max(op.revision or 1, existing[1] + 1)
                    merged["revision"] = new_rev
                    cursor.execute(
                        "UPDATE entities SET payload = ?, revision = ?, deleted = 0, server_revision = ? WHERE table_name = ? AND entity_id = ?",
                        (json.dumps(merged), new_rev, next_rev(), table, op.entityId),
                    )
                    result["entityRevision"] = new_rev
                else:
                    merged = {**(op.payload or {}), "id": op.entityId}
                    if table == "workItems":
                        new_items.append(merged)
                    new_rev = op.revision or 1
                    merged["revision"] = new_rev
                    cursor.execute(
                        "INSERT INTO entities (table_name, entity_id, revision, payload, deleted, server_revision) VALUES (?, ?, ?, ?, 0, ?)",
                        (table, op.entityId, new_rev, json.dumps(merged), next_rev()),
                    )
                    result["entityRevision"] = new_rev
            else:
                # Keep a marker row (with the last copy, for recovery) so other
                # devices learn about the delete and stale edits can't revive it.
                if existing:
                    cursor.execute(
                        "UPDATE entities SET deleted = 1, server_revision = ? WHERE table_name = ? AND entity_id = ?",
                        (next_rev(), table, op.entityId),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO entities (table_name, entity_id, revision, payload, deleted, server_revision) VALUES (?, ?, 1, ?, 1, ?)",
                        (table, op.entityId, json.dumps({"id": op.entityId}), next_rev()),
                    )

            op_results.append(result)
            processed_ops.add(op.operationId)
            # Stale and deleted outcomes are final answers too, so a retry gets the same one.
            cursor.execute(
                "INSERT INTO sync_operations (operation_id, client_id, entity_type, entity_id, operation) VALUES (?, ?, ?, ?, ?)",
                (op.operationId, op.clientId, op.entityType, op.entityId, op.operation),
            )
            if result["status"] == "applied":
                applied_ops.append(op)

        # Queue the applied changes for the Google Sheets backup.
        if applied_ops:
            cursor.execute(
                "INSERT INTO unsynced_batches (payload) VALUES (?)",
                (json.dumps({
                    "action": "processOperations",
                    "clientId": client_id,
                    "operations": [op.model_dump() for op in applied_ops],
                }),),
            )

    try:
        await db_writer.get(DB_PATH).write(apply_batch)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    for new_item in new_items:
        brain_tidy.maybe_submit(new_item)  # non-blocking; does nothing unless SAGE_BRAIN is on

    if applied_ops:
        # A post or reel follows its task when the task is moved on the project's board (content_link.py).
        moved = [op.entityId for op in applied_ops
                 if op.entityType == "workItems" and op.operation in ("save", "patch")
                 and any(k in (op.payload or {}) for k in ("stage", "status"))]
        if moved:
            _follow = asyncio.create_task(content_link.follow_ids(moved))
            _background_tasks.add(_follow)
            _follow.add_done_callback(_background_tasks.discard)
        await events.broadcast({
            "type": "SYNC_APPLIED",
            "serverRevision": new_server_rev,
            "changes": [
                {"entityType": op.entityType, "entityId": op.entityId, "operation": op.operation, "clientId": op.clientId}
                for op in applied_ops
            ],
        })

    return {
        "success": True,
        "serverRevision": new_server_rev if new_server_rev is not None else _current_revision(),
        "results": op_results,
    }


def _current_revision() -> int:
    conn = sqlite3.connect(DB_PATH)
    try:
        return get_server_revision(conn.cursor())
    finally:
        conn.close()


@app.post("/api/sync/clear")
async def clear_all(request: Request):
    # A stray call (a script, a retry, a curl in the wrong tab) must not wipe
    # everything, so the caller has to say so in words. Read by hand because
    # the browser sends text/plain to avoid a CORS preflight.
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        body = {}
    if not isinstance(body, dict) or body.get("confirm") != "DELETE":
        raise HTTPException(status_code=400, detail='Send {"confirm": "DELETE"} to clear all data.')
    try:
        saved = await asyncio.to_thread(backup.make_backup, "before-clear")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Couldn't save a backup first, so nothing was cleared: {e}")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM entities")
    cursor.execute("DELETE FROM sync_operations")
    # The revision keeps counting up, so devices that were closed during the
    # clear still see everything saved after it.
    new_rev = increment_server_revision(cursor)
    cursor.execute("INSERT INTO unsynced_batches (payload) VALUES (?)", (json.dumps({"action": "clearAll"}),))
    conn.commit()
    conn.close()

    await events.broadcast({"type": "SYNC_CLEARED", "serverRevision": new_rev})
    return {"success": True, "serverRevision": new_rev, "message": "All database records wiped.", "backup": saved.name}


@app.get("/api/backup/status")
def backup_status():
    return {"success": True, **backup.status()}


@app.post("/api/backup/run")
async def backup_run():
    try:
        path = await asyncio.to_thread(backup.make_backup, "manual")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Backup failed: {e}")
    return {"success": True, "file": path.name, **backup.status()}


def _dir_bytes(folder) -> int:
    total = 0
    for dirpath, _, names in os.walk(folder):
        for n in names:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
            except OSError:
                pass
    return total


@app.get("/api/pi-stats")
def pi_live_stats():
    """Live CPU, GPU, temperatures, memory, swap, uptime and free space on both drives."""
    return {"success": True, **pi_stats.snapshot()}


@app.get("/api/storage")
def storage_stats():
    """What the Pi is holding: the whole disk, and Sage's own files on it."""
    import shutil as _shutil
    db_file = Path(DB_PATH).resolve()
    home = db_file.parent
    try:
        disk = _shutil.disk_usage(home)
        disk_total, disk_used, disk_free = disk.total, disk.used, disk.free
    except OSError:
        disk_total = disk_used = disk_free = 0

    def _file_bytes(path) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    db_bytes = _file_bytes(db_file)
    for extra in ("-wal", "-shm"):
        db_bytes += _file_bytes(str(db_file) + extra)

    backup_status = backup.status()
    backup_bytes = _dir_bytes(backup_status["folder"]) if os.path.isdir(backup_status["folder"]) else 0

    drop_usage = drop.usage()

    return {
        "success": True,
        "disk": {"total": disk_total, "used": disk_used, "free": disk_free},
        "db": {"bytes": db_bytes, "path": str(db_file)},
        "backups": {"bytes": backup_bytes, "count": backup_status["count"], "folder": backup_status["folder"]},
        "drop": drop_usage,
        "card": data_dir.status(),
    }

# --- Quick-Add (Siri Shortcuts / Share Sheet / email capture) ---

class QuickAddRequest(BaseModel):
    text: str
    source: str = "api"  # api | email | siri | share-sheet | whatsapp


@app.post("/api/quick-add")
async def quick_add_endpoint(req: QuickAddRequest):
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")
    title_line, notes = quick_add.split_shared_text(text)
    parsed = quick_add.parse_quick_add(title_line or text)
    if req.source == "whatsapp" and "whatsapp" not in parsed.tags:
        parsed.tags.append("whatsapp")
    entity_id = f"qa-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S')}-{os.urandom(4).hex()}"
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload: Dict[str, Any] = {
        "id": entity_id,
        "title": parsed.title,
        "entityType": parsed.entity_type,
        "status": "todo",
        "isInbox": parsed.date is None,
        "isFocus": False,
        "createdAt": now_iso,
        "updatedAt": now_iso,
        "revision": 1,
        "source": req.source,
    }
    if notes:
        payload["description"] = notes
    if parsed.date:
        payload["dueDate"] = parsed.date
    if parsed.time:
        payload["dueTime"] = parsed.time
    if parsed.priority:
        payload["priority"] = parsed.priority
    if parsed.tags:
        payload["labels"] = parsed.tags
    if parsed.location:
        payload["location"] = parsed.location
    if parsed.repeat_rule:
        payload["repeatRule"] = parsed.repeat_rule
    if parsed.duration_minutes:
        payload["estimatedMinutes"] = parsed.duration_minutes

    conn = sqlite3.connect(DB_PATH)
    try:
        cursor = conn.cursor()
        # The web app expects every item to have a key like TASK-12.
        task_keys = sum(
            1 for (raw,) in cursor.execute("SELECT payload FROM entities WHERE table_name = 'workItems'")
            if str((json.loads(raw) or {}).get("key") or "").startswith("TASK")
        )
        payload["key"] = f"TASK-{task_keys + 1}"
        # Every task belongs to a project: the one it names, else the Inbox project.
        projects = [json.loads(r[0]) for r in cursor.execute("SELECT payload FROM entities WHERE table_name = 'projects' AND deleted = 0")]
        titles = [json.loads(r[0]) for r in cursor.execute("SELECT payload FROM entities WHERE table_name = 'workItems' AND deleted = 0")]
        if placement.needs_place(payload):
            payload["projectId"] = placement.choose_project(payload["title"], projects, titles) or placement.INBOX_PROJECT_ID
            if payload["projectId"] == placement.INBOX_PROJECT_ID and not any(p.get("id") == placement.INBOX_PROJECT_ID for p in projects):
                inbox_rev = increment_server_revision(cursor)
                cursor.execute(
                    "INSERT INTO entities (table_name, entity_id, revision, payload, deleted, server_revision) VALUES (?, ?, 1, ?, 0, ?)",
                    ("projects", placement.INBOX_PROJECT_ID, json.dumps(placement.inbox_project(now_iso)), inbox_rev),
                )
                cursor.execute(
                    "INSERT INTO sync_operations (operation_id, client_id, entity_type, entity_id, operation) VALUES (?, ?, ?, ?, ?)",
                    (f"quickadd-inbox-{entity_id}", req.source, "projects", placement.INBOX_PROJECT_ID, "save"),
                )
        next_rev = increment_server_revision(cursor)
        cursor.execute(
            "INSERT INTO entities (table_name, entity_id, revision, payload, deleted, server_revision) VALUES (?, ?, 1, ?, 0, ?)",
            ("workItems", entity_id, json.dumps(payload), next_rev),
        )
        cursor.execute(
            "INSERT INTO sync_operations (operation_id, client_id, entity_type, entity_id, operation) VALUES (?, ?, ?, ?, ?)",
            (f"quickadd-{entity_id}", req.source, "workItems", entity_id, "save"),
        )
        if GOOGLE_SHEETS_URL:
            cursor.execute(
                "INSERT INTO unsynced_batches (payload) VALUES (?)",
                (json.dumps({
                    "action": "processOperations",
                    "clientId": req.source,
                    "operations": [{
                        "operationId": f"quickadd-{entity_id}",
                        "clientId": req.source,
                        "entityType": "workItems",
                        "entityId": entity_id,
                        "operation": "save",
                        "revision": 1,
                        "payload": payload,
                    }],
                }),),
            )
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

    brain_tidy.maybe_submit(payload)

    await events.broadcast({
        "type": "SYNC_APPLIED",
        "serverRevision": next_rev,
        "changes": [{"entityType": "workItems", "entityId": entity_id, "operation": "save", "clientId": req.source}],
    })

    return {"success": True, "item": payload, "parsed": parsed.to_dict()}


# --- One Siri shortcut for everything (see voice_command.py) ---
import voice_command
import voice_siri

@app.get("/api/voice")
def voice_status():
    return {"success": True, "ai": voice_command.ai_available(), "engine": chat_capture.engine()}


@app.post("/api/voice")
async def voice_endpoint(request: Request):
    """Whatever was said or typed: understand it, do it, answer in a sentence Siri can speak.
    The body may be JSON, a form or a bare sentence; ?format=text answers with just the sentence.
    Every outcome, a failure too, comes back as 200 with a sentence to speak."""
    req = voice_command.read_request(await request.body(), request.headers.get("content-type", ""), dict(request.query_params))
    now = datetime.datetime.now(notifier._tz(notifier.get_prefs()))
    try:
        result = await voice_siri.handle(req["text"], now, req["dryRun"], _siri_client, _talk_after_device)
    except claude_api.ApiError as e:
        result = {"success": False, "say": f"Sage couldn't save that: {e}", "error": str(e)}
    except Exception as e:
        print(f"Voice command failed: {e}")
        result = {"success": False, "say": "Sage hit a problem with that one. Try again in a moment.", "error": str(e)}
    if request.query_params.get("format") == "text":
        return PlainTextResponse(result.get("say") or "")
    return result


# --- Notification quick-actions ---
class ItemActionRequest(BaseModel):
    source: str = "notification"

@app.post("/api/items/{item_id}/done")
async def item_done(item_id: str, req: ItemActionRequest):
    """Mark an item done from a notification action button."""
    saved = await item_actions.mark_done_async(item_id, req.source)
    if not saved:
        raise HTTPException(status_code=404, detail="Item not found")
    await events.broadcast(item_actions.change_event(saved[1], item_id, req.source))
    return {"ok": True, "id": item_id, "status": "done"}


@app.post("/api/items/{item_id}/snooze")
async def item_snooze(item_id: str, req: ItemActionRequest):
    """Snooze an item for 1 hour from a notification action button."""
    saved = await item_actions.snooze_async(item_id, req.source)
    if not saved:
        raise HTTPException(status_code=404, detail="Item not found")
    await events.broadcast(item_actions.change_event(saved[1], item_id, req.source))
    return {"ok": True, "id": item_id, "snoozedUntil": saved[0]["snoozedUntil"]}


@app.post("/api/items/{item_id}/untidy")
async def item_untidy(item_id: str, req: ItemActionRequest):
    """Put back the title the brain tidied (titleOriginal)."""
    saved = await item_actions.update_item_async(item_id, brain_tidy.untidy, req.source, "untidy")
    if not saved:
        raise HTTPException(status_code=404, detail="Item not found")
    await events.broadcast(item_actions.change_event(saved[1], item_id, req.source))
    return {"ok": True, "id": item_id, "title": saved[0]["title"]}


@app.post("/api/items/{item_id}/tomorrow")
async def item_tomorrow(item_id: str, req: ItemActionRequest):
    """Move an item to tomorrow from a notification action button."""
    import notifier as _notifier
    today = datetime.datetime.now(_notifier._tz(_notifier.get_prefs())).date()
    saved = await item_actions.move_to_tomorrow_async(item_id, req.source, today)
    if not saved:
        raise HTTPException(status_code=404, detail="Item not found")
    await events.broadcast(item_actions.change_event(saved[1], item_id, req.source))
    return {"ok": True, "id": item_id, "dueDate": saved[0]["dueDate"]}


import re

# --- AI Models ---
class TaskParseRequest(BaseModel):
    natural_language: str

# --- Helper to guarantee hallucination-proof parsing ---
def safe_parse_json(raw_text: str):
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    elif text.startswith("`"):
        text = re.sub(r"^`(?:json)?\s*", "", text)
        text = re.sub(r"\s*`$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find('{')
        end = text.rfind('}')
        if start != -1 and end != -1:
            return json.loads(text[start:end+1])
        start_arr = text.find('[')
        end_arr = text.rfind(']')
        if start_arr != -1 and end_arr != -1:
            return json.loads(text[start_arr:end_arr+1])
        raise ValueError("Failed to extract valid JSON from AI output.")

# --- AI Endpoints ---
@app.post("/api/parse-task")
def parse_task(req: TaskParseRequest):
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    prompt = f"""
    You are a strict data extraction AI. Extract distinct actionable tasks from the user's brain-dump input.
    Today's date is {today}.
    Respond ONLY with a raw JSON array containing task objects matching this exact structure:
    [
        {{
            "title": "Clear actionable task title",
            "dueDate": "YYYY-MM-DD or null if no date specified",
            "priority": "low" | "medium" | "high" | "urgent",
            "estimatedMinutes": 30,
            "isInbox": true
        }}
    ]
    If the user enters multiple tasks, separate them into multiple objects in the array.
    User Input: {req.natural_language}
    """
    # Groq, not the Pi's local Ollama model (which was removed to save memory).
    import canvas_thinker
    if canvas_thinker.groq_key():
        try:
            model = canvas_thinker._setting("GROQ_LLM_MODEL") or canvas_thinker.GROQ_DEFAULT_MODEL
            for name in dict.fromkeys([model, canvas_thinker.GROQ_FALLBACK_MODEL]):
                res = httpx.post(
                    canvas_thinker.GROQ_URL,
                    headers={"Authorization": f"Bearer {canvas_thinker.groq_key()}"},
                    json={"model": name, "temperature": 0.0, "max_tokens": 1024,
                          "messages": [{"role": "user", "content": prompt}]},
                    timeout=30,
                )
                if res.status_code == 200:
                    parsed = safe_parse_json(res.json()["choices"][0]["message"].get("content") or "")
                    return {"success": True, "data": parsed}
                if res.status_code == 401:
                    break  # bad key: no point trying the fallback model
        except Exception as e:
            print(f"parse-task: Groq failed, using the local parser: {e}")
            logstore.warn("quick_add", f"parse-task Groq failed: {e}")

    # No Groq key, or Groq couldn't answer: fall back to the offline regex
    # parser so "add milk at 6" still becomes a task without any AI running.
    try:
        q = quick_add.parse_quick_add((req.natural_language or "").strip())
        title = quick_add.strip_lead_in(q.title) or (req.natural_language or "").strip()
        return {"success": True, "data": [{
            "title": title,
            "dueDate": q.date,
            "priority": q.priority or "medium",
            "estimatedMinutes": q.duration_minutes or 30,
            "isInbox": not q.date,
        }]}
    except Exception as e:
        print(f"Error parsing task: {e}")
        logstore.warn("quick_add", f"Error parsing task: {e}")
        raise HTTPException(status_code=500, detail="Could not parse the task")

# --- Canvas thinking partner (see canvas_thinker.py) ---
import canvas_thinker

@app.get("/api/canvas/think")
def canvas_think_status():
    return {"success": True, "engine": canvas_thinker.engine()}

class GroqKeyRequest(BaseModel):
    key: str = ""

@app.get(API_SECRET_PATH)
def api_secret_for_this_device():
    """So a new device can fill in the server key without a terminal on the Pi.
    Reaching here took the key itself, the login password, or the Pi's own screen
    (require_api_key and require_login decide that), so it can show it."""
    return {"success": True, "set": bool(API_SECRET), "secret": API_SECRET}


@app.get("/api/settings/groq-key")
def groq_key_status():
    return {"success": True, **canvas_thinker.groq_key_status()}

@app.post("/api/settings/groq-key")
def save_groq_key(req: GroqKeyRequest):
    key = req.key.strip()
    if key:
        # Check it with Groq first, so a typo shows up here, not on the canvas.
        try:
            res = httpx.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=15)
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Couldn't reach Groq to check the key: {e}")
        if res.status_code == 401:
            raise HTTPException(status_code=400, detail="Groq says this key isn't valid.")
    canvas_thinker.save_groq_key(key)
    return {"success": True, **canvas_thinker.groq_key_status()}

@app.get("/api/settings/prices-key")
def prices_key_status():
    return {"success": True, **prices.twelve_status()}

@app.post("/api/settings/prices-key")
def save_prices_key(req: GroqKeyRequest):
    key = req.key.strip()
    if key:
        # Check it with Twelve Data first, so a typo shows up here, not as empty prices.
        try:
            res = httpx.get("https://api.twelvedata.com/api_usage", params={"apikey": key}, timeout=15)
            body = res.json()
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail=f"Couldn't reach Twelve Data to check the key: {e}")
        if res.status_code in (401, 403) or (isinstance(body, dict) and body.get("status") == "error"):
            raise HTTPException(status_code=400, detail="Twelve Data says this key isn't valid.")
    prices.save_twelve_key(key)
    return {"success": True, **prices.twelve_status()}

class LogSettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    maxBytes: Optional[int] = None


@app.get("/api/settings/logs")
def logs_settings():
    """The log toggle, size cap, bounds and how much is in use."""
    return {"success": True, **logstore.settings()}


@app.post("/api/settings/logs")
def save_logs_settings(req: LogSettingsRequest):
    """Turn Sage's own logging on or off and set how much it keeps."""
    cfg = logstore.update(enabled=req.enabled, max_bytes=req.maxBytes)
    logstore.info("server", f"Log settings changed: enabled={cfg['enabled']}, cap={cfg['maxBytes']} bytes")
    return {"success": True, **cfg}


@app.get("/api/logs")
def read_logs(since: str = "", level: str = "", source: str = "", q: str = "", limit: int = 100):
    """The recent log, newest first, for the Settings screen and the connector."""
    return {"success": True, **logstore.read(since=since, level=level, source=source, q=q, limit=limit)}


@app.get("/api/logs/slow")
def read_slow_logs(since: str = "", limit: int = 50):
    """Requests that took SAGE_SLOW_MS (default 800 ms) or longer, newest first.
    Each line ends with the request id, which is also the X-Request-Id header."""
    return {"success": True, "slowMs": SLOW_MS, **logstore.read(since=since, source="slow", limit=limit)}


@app.post("/api/logs/clear")
def clear_logs():
    logstore.clear()
    logstore.info("server", "Log cleared")
    return {"success": True, **logstore.settings()}


# --- Event registry (event_registry.py) -----------------------------------
# The new structured event stream: every action, reaction, check, Herald line,
# backup, sync, notifier push, BLE event, worker tick, request. The live
# ``/events`` page watches the stream; the ``sage_registry`` connector reads
# the store.


class RegistrySettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    maxRows: Optional[int] = None
    maxAgeDays: Optional[int] = None


@app.get("/api/registry")
def registry_read(since: str = "", level: str = "", source: str = "",
                  kind: str = "", q: str = "", limit: int = 200):
    return {"success": True, **event_registry.read(
        since=since, level=level, source=source, kind=kind, q=q, limit=limit,
    )}


@app.get("/api/registry/settings")
def registry_get_settings():
    return {"success": True, **event_registry.settings()}


@app.post("/api/registry/settings")
def registry_set_settings(req: RegistrySettingsRequest):
    cfg = event_registry.update(
        enabled=req.enabled, max_rows=req.maxRows, max_age_days=req.maxAgeDays,
    )
    event_registry.event(
        "settings.registry",
        f"Registry settings changed: enabled={cfg['enabled']}, cap={cfg['maxRows']} rows, keep={cfg['maxAgeDays']}d",
        source="server",
    )
    return {"success": True, **cfg}


@app.post("/api/registry/clear")
def registry_clear():
    event_registry.event("registry.clear", "Event registry cleared", source="server")
    event_registry.clear()
    return {"success": True, **event_registry.settings()}


@app.get("/api/registry/stream")
async def registry_stream():
    """Server-sent events for the live ``/events`` page.

    Each event is one JSON object; the page appends it to the top of the list.
    A heartbeat comment every 15 s keeps proxies and browsers from hanging up.
    """
    q = event_registry.subscribe()

    async def gen():
        try:
            yield b": connected\n\n"
            last_beat = time.monotonic()
            while True:
                try:
                    row = await asyncio.wait_for(asyncio.to_thread(q.get, True, 5.0), timeout=15)
                    payload = json.dumps(row, ensure_ascii=False, default=str)
                    yield f"data: {payload}\n\n".encode("utf-8")
                except asyncio.TimeoutError:
                    pass
                except Exception:
                    break
                now = time.monotonic()
                if now - last_beat >= 15:
                    yield b": beat\n\n"
                    last_beat = now
        finally:
            event_registry.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


_EVENTS_PAGE_HTML = """<!doctype html>
<html lang=\"en\">
<head>
<meta charset=\"utf-8\" />
<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\" />
<title>Sage events</title>
<style>
  :root { color-scheme: light dark; --bg:#fff; --fg:#111; --muted:#6b7280; --card:#f8fafc; --line:#e5e7eb; --info:#2563eb; --warn:#ca8a04; --error:#dc2626; --debug:#6b7280; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#0b0f17; --fg:#e5e7eb; --muted:#9ca3af; --card:#111827; --line:#1f2937; }
  }
  * { box-sizing: border-box; }
  html,body { margin:0; height:100%; background:var(--bg); color:var(--fg); font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',Roboto,Inter,sans-serif; }
  header { position:sticky; top:0; z-index:10; background:var(--bg); border-bottom:1px solid var(--line); padding:12px 16px; }
  header h1 { margin:0 0 6px; font-size:16px; letter-spacing:.02em; }
  header .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; font-size:12px; }
  input,select,button { font:inherit; color:inherit; background:var(--card); border:1px solid var(--line); border-radius:8px; padding:6px 8px; }
  button { cursor:pointer; }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--muted); display:inline-block; }
  .dot.live { background:#22c55e; box-shadow:0 0 0 4px rgba(34,197,94,.15); animation: pulse 1.6s infinite; }
  @keyframes pulse { 50% { box-shadow:0 0 0 7px rgba(34,197,94,0); } }
  main { padding:12px 16px 40px; max-width:1100px; margin:0 auto; }
  .event { display:grid; grid-template-columns: 170px 90px 140px 1fr; gap:10px; padding:8px 10px; border-bottom:1px solid var(--line); font-size:13px; align-items:start; }
  .event:hover { background:var(--card); }
  .t { color:var(--muted); font-variant-numeric: tabular-nums; font-size:12px; }
  .l { font-weight:600; font-size:11px; text-transform:uppercase; letter-spacing:.05em; }
  .l.info { color:var(--info); } .l.warn { color:var(--warn); } .l.error { color:var(--error); } .l.debug { color:var(--debug); }
  .k { color:var(--muted); font-size:12px; }
  .s { line-height:1.4; word-break:break-word; }
  .actor { color:var(--muted); font-size:11px; margin-left:6px; }
  details.data { margin-top:4px; font-size:11px; }
  details.data pre { background:var(--card); padding:6px 8px; border-radius:6px; margin:4px 0 0; white-space:pre-wrap; word-break:break-all; }
  .empty { color:var(--muted); padding:30px; text-align:center; }
  footer { padding:16px; text-align:center; color:var(--muted); font-size:11px; }
  @media (max-width:640px) {
    .event { grid-template-columns: 90px 1fr; }
    .event .l, .event .k { grid-column: 2 / -1; font-size:10px; }
    .t { font-size:11px; }
  }
</style>
</head>
<body>
<header>
  <h1>Sage events <span class=\"dot\" id=\"live\" title=\"live\"></span></h1>
  <div class=\"row\">
    <label><span class=\"k\">Level</span>
      <select id=\"level\">
        <option value=\"\">all</option><option value=\"debug\">debug+</option>
        <option value=\"info\" selected>info+</option><option value=\"warn\">warn+</option><option value=\"error\">error</option>
      </select>
    </label>
    <label><span class=\"k\">Source</span> <input id=\"source\" placeholder=\"server, speaker…\" size=\"12\"></label>
    <label><span class=\"k\">Kind</span> <input id=\"kind\" placeholder=\"herald, backup…\" size=\"12\"></label>
    <label><span class=\"k\">Search</span> <input id=\"q\" placeholder=\"any text…\" size=\"20\"></label>
    <button id=\"pause\">Pause</button>
    <button id=\"clear\" title=\"Clear the on-screen list\">Clear view</button>
    <span class=\"k\" id=\"count\"></span>
    <span class=\"k\" style=\"margin-left:auto\"><a href=\"/\" style=\"color:inherit\">&larr; back to Sage</a></span>
  </div>
</header>
<main>
  <div id=\"list\"></div>
  <div class=\"empty\" id=\"empty\">Loading…</div>
</main>
<footer>Live stream from <code>/api/registry/stream</code> · history from <code>/api/registry</code></footer>
<script>
(function(){
  const list = document.getElementById('list');
  const empty = document.getElementById('empty');
  const count = document.getElementById('count');
  const live = document.getElementById('live');
  const levelEl = document.getElementById('level');
  const sourceEl = document.getElementById('source');
  const kindEl = document.getElementById('kind');
  const qEl = document.getElementById('q');
  const pauseBtn = document.getElementById('pause');
  const clearBtn = document.getElementById('clear');
  const LEVELS = ['debug','info','warn','error'];
  let paused = false; let shown = 0; const MAX_ROWS = 2000;
  function escapeHtml(s){ return (s||'').replace(/[&<>\"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c])); }
  function matches(row){
    const lv = levelEl.value; if (lv && LEVELS.indexOf(row.level) < LEVELS.indexOf(lv)) return false;
    const src = sourceEl.value.trim().toLowerCase(); if (src && (row.source||'').toLowerCase().indexOf(src)<0) return false;
    const kd = kindEl.value.trim().toLowerCase(); if (kd && (row.kind||'').toLowerCase().indexOf(kd)<0) return false;
    const q = qEl.value.trim().toLowerCase();
    if (q){ const hay = ((row.summary||'')+' '+(row.actor||'')).toLowerCase(); if (hay.indexOf(q)<0) return false; }
    return true;
  }
  function format(row){
    const t = (row.ts||'').replace('T',' ').replace('Z','').slice(0,23);
    const actor = row.actor ? `<span class=\"actor\">· ${escapeHtml(row.actor)}</span>` : '';
    let data = '';
    if (row.data){ try { const txt = typeof row.data==='string' ? row.data : JSON.stringify(row.data, null, 2); data = `<details class=\"data\"><summary class=\"k\">data</summary><pre>${escapeHtml(txt)}</pre></details>`; } catch(e){} }
    return `<div class=\"event\"><div class=\"t\">${escapeHtml(t)}</div><div class=\"l ${escapeHtml(row.level)}\">${escapeHtml(row.level)}</div><div class=\"k\">${escapeHtml(row.source)}/${escapeHtml(row.kind)}</div><div class=\"s\">${escapeHtml(row.summary)}${actor}${data}</div></div>`;
  }
  function add(row, prepend){
    if (!matches(row)) return;
    const node = document.createElement('div'); node.innerHTML = format(row); const el = node.firstElementChild;
    if (prepend) list.insertBefore(el, list.firstChild); else list.appendChild(el);
    shown++;
    while (list.childNodes.length > MAX_ROWS) list.removeChild(list.lastChild);
    count.textContent = shown + ' events';
    empty.style.display = 'none';
  }
  function reloadHistory(){
    const p = new URLSearchParams({ limit: '400' });
    if (levelEl.value) p.set('level', levelEl.value);
    if (sourceEl.value) p.set('source', sourceEl.value);
    if (kindEl.value) p.set('kind', kindEl.value);
    if (qEl.value) p.set('q', qEl.value);
    list.innerHTML = ''; shown = 0; empty.style.display = 'block'; empty.textContent = 'Loading…';
    fetch('/api/registry?'+p.toString(), { credentials: 'same-origin' })
      .then(r => r.json())
      .then(j => {
        (j.entries||[]).slice().reverse().forEach(r => add(r, true));
        if (shown === 0){ empty.textContent = 'No events match these filters.'; empty.style.display='block'; }
      })
      .catch(() => { empty.textContent = 'Could not load history.'; empty.style.display='block'; });
  }
  let es = null;
  function openStream(){
    try { es && es.close(); } catch(e){}
    es = new EventSource('/api/registry/stream', { withCredentials: true });
    es.onopen = () => live.classList.add('live');
    es.onerror = () => { live.classList.remove('live'); setTimeout(openStream, 3000); };
    es.onmessage = e => { if (paused) return; try { add(JSON.parse(e.data), true); } catch(err){} };
  }
  [levelEl, sourceEl, kindEl, qEl].forEach(el => el.addEventListener('input', () => { clearTimeout(window._t); window._t = setTimeout(reloadHistory, 250); }));
  pauseBtn.addEventListener('click', () => { paused = !paused; pauseBtn.textContent = paused ? 'Resume' : 'Pause'; });
  clearBtn.addEventListener('click', () => { list.innerHTML = ''; shown = 0; empty.textContent = 'Cleared. New events will appear here.'; empty.style.display = 'block'; count.textContent = ''; });
  reloadHistory();
  openStream();
})();
</script>
</body>
</html>
"""


@app.get("/events", include_in_schema=False)
def events_page(request: Request):
    # Behind the same gate as the rest of the app.
    if access_gate.enabled and not logged_in(request):
        return RedirectResponse(f"/login?next=/events", status_code=303)
    resp = HTMLResponse(_EVENTS_PAGE_HTML)
    # The page's fetch and EventSource can't carry the x-sage-key header
    # (EventSource has no custom-header API), so we hand them a short-lived
    # cookie the registry routes accept. Scoped to /api/registry only.
    if API_SECRET:
        resp.set_cookie(
            "sage_events_key", API_SECRET,
            max_age=86400, httponly=True, samesite="lax", path="/api/registry",
        )
    return resp


@app.post("/api/canvas/think")
def canvas_think(req: canvas_thinker.CanvasThinkRequest):
    try:
        return {"success": True, **canvas_thinker.think(req)}
    except Exception as e:
        print(f"Canvas thinker failed: {e}")
        logstore.error("canvas", f"Canvas thinker failed: {e}")
        raise HTTPException(status_code=502, detail=f"The thinking partner couldn't answer: {e}")

# --- Chat capture in New Item (see chat_capture.py) ---
import chat_capture

@app.get("/api/chat-capture")
def chat_capture_status():
    return {"success": True, "engine": chat_capture.engine()}

@app.post("/api/chat-capture")
def chat_capture_run(req: chat_capture.ChatCaptureRequest):
    try:
        return {"success": True, **chat_capture.capture(req)}
    except Exception as e:
        print(f"Chat capture failed: {e}")
        raise HTTPException(status_code=502, detail=f"Chat capture couldn't ask the AI: {e}")

# --- Public link (see public_link.py) ---
import public_link

@app.get("/api/public-url")
def public_url():
    return {"success": True, **public_link.find()}

# --- Notifications (see notifier.py) ---
import notifier
import uptime
import content_archive
import content_schedule
import posted_cleanup
import posts
import reels
import content_link
notifier.init_tables()


def _notification_config() -> dict:
    prefs = notifier.get_prefs()
    return {
        "success": True,
        "pushAvailable": notifier.push_available(),
        "vapidPublicKey": notifier.vapid_public_key(),
        "prefs": prefs,
        "devices": [{"label": d["label"], "endpoint": d["endpoint"], "lastSuccessAt": d["lastSuccessAt"]} for d in notifier.list_devices()],
        "emailPasswordSet": bool(notifier.smtp_password()),
        "emailReady": notifier.email_ready(prefs),
    }


@app.get("/api/notifications")
def notification_config():
    return _notification_config()


class PushSubscribeRequest(BaseModel):
    subscription: Dict[str, Any]
    label: str = "This device"
    timezone: Optional[str] = None


@app.post("/api/notifications/subscribe")
def push_subscribe(req: PushSubscribeRequest):
    try:
        notifier.save_subscription(req.subscription, req.label)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if req.timezone and not notifier.get_prefs()["timezoneChosen"]:
        try:
            # Adopted once, from the first device; changing it later is done in Settings.
            notifier.save_prefs({"timezone": req.timezone, "timezoneChosen": True})
        except ValueError as e:
            # Keep the device either way; times stay in the last good timezone.
            print(f"Ignoring the timezone this device sent: {e}")
    return _notification_config()


class PushUnsubscribeRequest(BaseModel):
    endpoint: str


@app.post("/api/notifications/unsubscribe")
def push_unsubscribe(req: PushUnsubscribeRequest):
    notifier.remove_subscription(req.endpoint)
    return _notification_config()


@app.put("/api/notifications/prefs")
def update_notification_prefs(update: Dict[str, Any]):
    try:
        notifier.save_prefs(update)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _notification_config()


class EmailPasswordRequest(BaseModel):
    password: str = ""


@app.post("/api/notifications/email-password")
def save_email_password(req: EmailPasswordRequest):
    notifier.save_smtp_password(req.password)
    return _notification_config()


def _email_capture_config() -> dict:
    prefs = notifier.get_prefs()
    cap = prefs.get("emailCapture", {})
    return {
        "success": True,
        "emailCapture": cap,
        # Its own password, as opposed to the notification email's one it
        # falls back to (usesEmailPassword).
        "imapPasswordSet": bool(notifier.own_imap_password()),
        "usesEmailPassword": not notifier.own_imap_password() and bool(notifier.smtp_password()),
        "emailAccount": prefs.get("email", {}).get("smtpUser", ""),
        "mailbox": notifier.imap_user(prefs),
        "emailCaptureReady": notifier.email_capture_ready(prefs),
    }


@app.get("/api/email-capture")
def email_capture_config():
    return _email_capture_config()


class ImapPasswordRequest(BaseModel):
    password: str = ""


@app.post("/api/email-capture/password")
def save_imap_password(req: ImapPasswordRequest):
    notifier.save_imap_password(req.password)
    return _email_capture_config()


@app.put("/api/email-capture/prefs")
def update_email_capture_prefs(update: Dict[str, Any]):
    try:
        notifier.save_prefs({"emailCapture": update})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _email_capture_config()


@app.post("/api/email-capture/test")
async def test_email_capture():
    prefs = notifier.get_prefs()
    if not notifier.email_capture_ready(prefs):
        raise HTTPException(status_code=400, detail="Email capture is not set up yet. Turn it on and make sure there is an email password (the notification one is used by default).")
    try:
        items = await asyncio.to_thread(notifier.check_email_inbox, prefs)
        if items:
            rev = await asyncio.to_thread(notifier.insert_captured_items, items)
            if rev:
                await events.broadcast({
                    "type": "SYNC_APPLIED",
                    "serverRevision": rev,
                    "changes": [
                        {"entityType": "workItems", "entityId": item["id"], "operation": "save", "clientId": "email-capture"}
                        for item in items
                    ],
                })
        return {"success": True, "captured": len(items), "items": [{"title": i["title"]} for i in items]}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"IMAP check failed: {e}")


class NotificationTestRequest(BaseModel):
    channel: str = "push"  # "push" or "email"
    endpoint: Optional[str] = None


@app.post("/api/notifications/test")
async def test_notification(req: NotificationTestRequest):
    prefs = notifier.get_prefs()
    if req.channel == "email":
        if not (prefs["email"]["to"] and notifier.smtp_password()):
            raise HTTPException(status_code=400, detail="Add the address and app password first.")
        intro = "Email from Sage works. Your morning plan will arrive like this."
        try:
            await asyncio.to_thread(
                notifier.send_email, prefs, "Sage test email",
                notifier.email_text("You're all set", intro, [], ""), notifier.email_html("You're all set", intro, [], ""),
            )
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Couldn't send: {e}")
        return {"success": True}
    message = {"title": "Sage notifications are on", "body": "Reminders and your morning plan will show up here.", "tag": "test", "url": "/", "urgency": "high", "ttl": 600}
    results = await asyncio.to_thread(notifier.send_push, message, req.endpoint, prefs)
    if not results:
        raise HTTPException(status_code=400, detail="No device has notifications turned on yet.")
    return {"success": any(r["ok"] for r in results), "results": results}


# --- Phone over Bluetooth (see phone_link.py) ---
# The iPhone's notifications, now playing and home/away, shown in a corner of
# the web app. Live changes go out on /ws as PHONE_* events.
class PhoneNotification(BaseModel):
    app: Optional[str] = "Phone"
    title: str
    message: Optional[str] = ""
    category: Optional[str] = "other"   # "incoming call" shows the call card on the clock


class PhoneCommand(BaseModel):
    command: str  # play, pause, toggle, next, previous


@app.get("/api/phone")
def phone_state():
    return {"success": True, **phone_link.link.snapshot()}


# --- Work mode and Chill mode (see life_mode.py) ---
# Chill shows only personal items and holds work reminders; Auto follows the
# phone's home/away. Changes go out on /ws as LIFE_MODE.
def _phone_presence():
    link = phone_link.link
    return bool(link.available and link.last_seen), bool(link.home)


life_mode.presence = _phone_presence
life_mode.last_seen = lambda: float(phone_link.link.last_seen or 0)


def _life_mode_state() -> dict:
    return {"success": True, **life_mode.current(), "held": len(life_mode.held()), "phoneLink": phone_link.link.available,
            "welcome": life_mode.pending_welcome()}


@app.get("/api/life-mode")
def life_mode_state():
    return _life_mode_state()


@app.put("/api/life-mode")
async def life_mode_update(update: Dict[str, Any]):
    try:
        life_mode.update_settings(update)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    state = _life_mode_state()
    await events.broadcast({"type": "LIFE_MODE", **{k: v for k, v in state.items() if k != "success"}})
    return state


@app.post("/api/life-mode/welcomed")
async def life_mode_welcomed(body: Dict[str, Any]):
    """The web app showed Welcome home; don't show it again for this arrival."""
    life_mode.mark_welcomed(body.get("id"))
    state = _life_mode_state()
    await events.broadcast({"type": "LIFE_MODE", **{k: v for k, v in state.items() if k != "success"}})
    return state


@app.post("/api/life-mode/leave")
async def life_mode_leave():
    """The "Leaving the room" button: say the goodbye now and switch to Work,
    instead of waiting for Bluetooth to notice the phone has gone. The cached
    goodbye line is reused (Herald won't repeat it if the phone drops seconds
    later), and the next real arrival still welcomes you as usual."""
    await asyncio.to_thread(_on_leave)
    await asyncio.to_thread(life_mode.set_mode, "work")
    state = _life_mode_state()
    await events.broadcast({"type": "LIFE_MODE", **{k: v for k, v in state.items() if k != "success"}})
    return state


# --- Where you are: Home, Work or out, from iPhone Shortcuts (see location.py) ---
@app.get("/api/presence/location")
def where_state():
    return {"success": True, **location.state()}


@app.post("/api/presence/location")
async def where_event(body: Dict[str, Any]):
    """An iPhone Shortcuts "When I arrive / leave" automation. Body:
    {"place": "Home", "action": "arrive" | "leave"}."""
    try:
        result = await asyncio.to_thread(location.record, body.get("place"), str(body.get("action") or "").lower())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    nudged = 0
    if result["changed"] and result["here"]:
        import notifier
        try:
            nudged = await asyncio.to_thread(notifier.place_nudge, result["here"]["place"])
        except Exception as e:
            print(f"Place nudge failed: {e}")
    await events.broadcast({"type": "WHERE", **{k: v for k, v in result.items() if k != "changed"}})
    return {"success": True, **result, "nudged": nudged}


@app.put("/api/presence/places/{name}")
async def where_set_kind(name: str, body: Dict[str, Any]):
    try:
        state = await asyncio.to_thread(location.set_kind, name, str(body.get("kind") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await events.broadcast({"type": "WHERE", **state})
    return {"success": True, **state}


@app.delete("/api/presence/places/{name}")
async def where_remove(name: str):
    state = await asyncio.to_thread(location.remove_place, name)
    await events.broadcast({"type": "WHERE", **state})
    return {"success": True, **state}


@app.post("/api/phone/notifications")
async def phone_add_notification(item: PhoneNotification):
    """Shows a notification as if the phone sent it. Handy for trying the
    corner panel, and for scripts on the Pi."""
    await phone_link.link.add_notification(item.dict())
    return {"success": True}


@app.delete("/api/phone/notifications/{notification_id}")
async def phone_dismiss(notification_id: str):
    if notification_id == "all":
        await phone_link.link.clear_notifications()
    else:
        await phone_link.link.remove_notification(notification_id)
    return {"success": True}


@app.post("/api/phone/media")
async def phone_media(cmd: PhoneCommand):
    if cmd.command not in phone_link.COMMANDS:
        raise HTTPException(status_code=400, detail="Unknown command")
    if not await phone_link.link.send_command(cmd.command):
        raise HTTPException(status_code=409, detail="Phone media controls are not connected")
    return {"success": True}


# --- Web app ---
# Mounted last so every /api route above wins over a same-named file.
# --- Bluetooth management (see bluetooth_control.py) ---
class BluetoothToggle(BaseModel):
    on: bool
    seconds: Optional[int] = None


class BluetoothName(BaseModel):
    name: str


class BluetoothDecision(BaseModel):
    accept: bool


def _bluetooth():
    control = phone_link.link.control
    if control is None:
        raise HTTPException(status_code=409, detail="Bluetooth isn't available on this machine.")
    return control


async def _bluetooth_do(action):
    control = _bluetooth()
    try:
        await action(control)
    except HTTPException:
        raise
    except (ValueError, LookupError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        import bluetooth_control
        raise HTTPException(status_code=502, detail=bluetooth_control.friendly(e))
    return {"success": True, **control.latest}


@app.get("/api/bluetooth")
async def bluetooth_state():
    control = phone_link.link.control
    if control is None:
        return {"success": True, "available": False, "reason": "Bluetooth isn't available on this machine."}
    return {"success": True, **await control.refresh()}


@app.post("/api/bluetooth/power")
async def bluetooth_power(req: BluetoothToggle):
    return await _bluetooth_do(lambda c: c.set_power(req.on))


@app.post("/api/bluetooth/pairing")
async def bluetooth_pairing(req: BluetoothToggle):
    return await _bluetooth_do(lambda c: c.set_pairing(req.on, req.seconds or 180))


@app.post("/api/bluetooth/scan")
async def bluetooth_scan(req: BluetoothToggle):
    return await _bluetooth_do(lambda c: c.set_scan(req.on))


@app.post("/api/bluetooth/name")
async def bluetooth_name(req: BluetoothName):
    return await _bluetooth_do(lambda c: c.rename(req.name))


@app.post("/api/bluetooth/confirm")
async def bluetooth_confirm(req: BluetoothDecision):
    control = _bluetooth()
    if not await control.confirm(req.accept):
        raise HTTPException(status_code=409, detail="Nothing is waiting to be confirmed.")
    return {"success": True, **control.latest}


@app.post("/api/bluetooth/devices/{address}/{action}")
async def bluetooth_device(address: str, action: str):
    return await _bluetooth_do(lambda c: c.device_action(address, action))


# --- Soundbar: greeting and spoken reminders (see speaker.py) ---
def _on_arrival(away_s: float = 0.0) -> None:
    speaker.speaker.on_arrival(away_s)      # Herald first...
    room_music.room.on_arrival(away_s)      # ...then soft music (waits for Herald to finish)


def _journal(kind: str) -> None:
    try:
        j = herald_journal.load()
        herald_journal.save((herald_journal.leave if kind == "leave" else herald_journal.arrive)(j, time.time()))
    except Exception as e:
        print(f"Presence journal failed: {e}")


@app.get("/api/herald/presence")
async def herald_presence(days: int = 7):
    """When you were home: a bar per day, for the presence card."""
    import notifier
    tz = notifier._tz(notifier.get_prefs())
    j = await asyncio.to_thread(herald_journal.load)
    known, home = await asyncio.to_thread(_phone_presence)
    if herald_journal.is_out(j) and known and home and time.time() - j["trips"][-1]["out"] > 600:      # pressed Leave but stayed: the phone never dropped
        j = herald_journal.arrive(j, time.time())
        await asyncio.to_thread(herald_journal.save, j)
    return {"success": True, **herald_journal.report(j, tz, time.time(), max(1, min(days, 30)))}


@app.get("/api/plans")
async def plans_waiting():
    """Plans Herald spotted in messages, waiting for you to add or dismiss them."""
    drafts = await asyncio.to_thread(plan_watch.load)
    return {"success": True, "plans": plan_watch.waiting(drafts, time.time())}


@app.post("/api/plans/{plan_id}/dismiss")
async def plan_dismiss(plan_id: str):
    drafts = await asyncio.to_thread(plan_watch.load)
    if not plan_watch.set_status(drafts, plan_id, "dismissed"):
        raise HTTPException(status_code=404, detail="No such plan waiting")
    await asyncio.to_thread(plan_watch.save, drafts)
    return {"success": True}


@app.post("/api/plans/{plan_id}/accept")
async def plan_accept(plan_id: str):
    """Make the to-do for a plan Herald spotted."""
    import notifier
    drafts = await asyncio.to_thread(plan_watch.load)
    draft = plan_watch.set_status(drafts, plan_id, "added")
    if not draft:
        raise HTTPException(status_code=404, detail="No such plan waiting")
    tz = notifier._tz(notifier.get_prefs())
    today = datetime.datetime.now(tz).date().isoformat()
    payload = plan_watch.item_payload(draft, today, item_actions.utc_now().isoformat())
    item, rev = await asyncio.to_thread(item_actions.create_item, payload, "plan", "plan-accepted")
    await asyncio.to_thread(plan_watch.save, drafts)
    await events.broadcast(item_actions.change_event(rev, item["id"], "plan"))
    return {"success": True, "id": item["id"]}


def _on_leave() -> None:
    _journal("leave")
    speaker.speaker.on_leave()
    room_music.room.on_leave()


life_mode.on_arrival = _on_arrival
life_mode.on_return = lambda away_s: _journal("arrive")
life_mode.on_leave = _on_leave
life_mode.on_leaving = speaker.speaker.on_leaving
life_mode.on_flap_back = speaker.speaker.on_flap_back
uptime.on_back_online = speaker.speaker.on_back_online
def _on_phone_call(event: str, uid: str = "") -> None:
    room_music.room.on_call_event(event, uid)
    speaker.speaker.on_call_event(event, uid)


phone_link.on_phone_call = _on_phone_call
phone_link.on_phone_battery = speaker.speaker.on_phone_battery
# Phone drops off Bluetooth = you've left, unless the 5 minute delay is switched on.
phone_link.away_after = lambda: speaker.away_delay(phone_link.link.battery, speaker.get_settings().get("leaveInstantly", True), phone_link.QUICK_AWAY_AFTER, phone_link.AWAY_AFTER)
# One Bluetooth radio: while music streams to the soundbar, the phone link
# backs off its reconnect tries (each one stalled the music for a moment).
# Only when that music goes over Bluetooth: with the USB sound card the radio is free.
phone_link.audio_busy = lambda: (not speaker.uses_usb(speaker.get_settings())) and (spotify.connect.playing() or speaker.speaker.passing())
notifier.speak_reminder = speaker.speaker.on_reminder
posts.on_content_ready = speaker.speaker.on_content_ready
posts.on_post_due = speaker.speaker.on_post_due
from desk import desk as desk_wake  # noqa: E402
desk_wake.on_wake = speaker.speaker.on_wake
desk_wake.on_ring = speaker.speaker.on_alarm_ring
desk_wake.on_focus = speaker.speaker.on_focus   # Herald waits out a focus session
desk_wake.on_spotify = spotify.connect.control   # LUMO's song buttons
desk_wake.on_quiet = speaker.speaker.toggle_quiet
from desk import run as desk_hooks  # noqa: E402
speaker.speaker.on_voice = desk_hooks.voice     # Sage's words on the clock while it speaks
speaker.speaker.on_moment = desk_hooks.moment   # night look, and no phone cards on a call or asleep
speaker.speaker.on_briefed = desk_hooks.briefed


# Herald's recap and the clock's Missed screen both want what the phone got while you were out.
def _on_phone_notification(entry: dict) -> None:
    if entry.get("preExisting"):   # live ones reach the desk as /ws events
        desk_hooks.phone_note(entry)
    speaker.speaker.on_phone_notification(entry)


phone_link.fetch_existing = lambda: speaker.speaker.wants_existing() or desk_hooks.wants_existing()
phone_link.keep_existing = speaker.speaker.wants_existing
phone_link.on_phone_notification = _on_phone_notification


@app.get("/api/speaker")
async def speaker_state():
    return {"success": True, **(await asyncio.to_thread(speaker.speaker.snapshot))}


@app.get("/api/day-sense")
async def day_sense_state():
    """What Day Sense makes of the moment (Herald holds its lines while it says asleep), and why."""
    return {"success": True, **_day_sense_view()}


@app.post("/api/day-sense/wrong")
async def day_sense_wrong():
    """"That's wrong, I'm awake": ends the state and keeps a wrongly guessed night out of what Sage learns."""
    return {"success": True, **speaker.speaker.day_wrong()}


class HushRequest(BaseModel):
    minutes: int = 20
    off: bool = False


@app.post("/api/herald/hush")
async def herald_hush(req: HushRequest):
    """A call Sage can't see (one you dial, a meeting on the PC): Herald waits for `minutes`, or `off` ends it with one catch-up line."""
    if req.off:
        speaker.speaker.hush_off()
    else:
        speaker.speaker.hush(req.minutes)
    return {"success": True}


class PresenceHint(BaseModel):
    kind: str


HINTS = ("call_start", "call_end", "sleep_on", "sleep_off")


@app.post("/api/presence/hint")
async def presence_hint(req: PresenceHint):
    """An iPhone Shortcut says what is going on: Phone/WhatsApp opened or closed (call), Sleep Focus on or off."""
    kind = req.kind.strip().lower()
    if kind not in HINTS:
        raise HTTPException(status_code=400, detail=f"kind must be one of: {', '.join(HINTS)}.")
    if kind == "call_start":
        speaker.speaker.hush(10)
    elif kind == "call_end":
        speaker.speaker.hush_off()
    else:
        day_sense.focus(kind == "sleep_on")
    return {"success": True, "kind": kind}


@app.get("/api/speaker/quiet")
async def speaker_quiet_state():
    """Normal, quiet (until when) or sleeping, plus the learned bedtime."""
    return {"success": True, **speaker.herald_quiet.view(speaker.speaker.now())}


@app.post("/api/speaker/quiet")
async def speaker_quiet(body: Dict[str, Any]):
    """{mode: quiet|sleep|off, minutes?}: quiet with no minutes is an hour, asked again by push."""
    mode = str(body.get("mode") or "")
    if mode not in ("quiet", "sleep", "off"):
        raise HTTPException(status_code=400, detail="Mode is quiet, sleep or off.")
    minutes = None
    if body.get("minutes") is not None:
        try:
            minutes = max(1, min(720, int(body["minutes"])))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Minutes should be a number.")
    await asyncio.to_thread(speaker.speaker.apply_quiet, mode, minutes)
    return await speaker_quiet_state()


@app.post("/api/speaker/quiet/answer")
async def speaker_quiet_answer(body: Dict[str, Any]):
    """The "Still keep Herald quiet?" push: yes keeps it another hour, no ends it."""
    await asyncio.to_thread(speaker.speaker.answer_quiet, bool(body.get("yes")))
    return await speaker_quiet_state()


@app.post("/api/speaker/settings")
async def speaker_settings(update: Dict[str, Any]):
    try:
        await asyncio.to_thread(speaker.save_settings, update)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    if "masterVolume" in update:
        speaker.speaker.master = {"ok": None, "control": "", "why": ""}
        settings_now = await asyncio.to_thread(speaker.get_settings)
        speaker.speaker.master = await asyncio.to_thread(speaker.apply_master, settings_now)
    await speaker.speaker._publish(force=True)
    await spotify.connect.follow_output()  # surround or soundbar changed: move the music too
    return await speaker_state()


def _brain_memory() -> dict:
    return {"success": True, "enabled": brain.enabled(), "user": memory.user(), "facts": memory.all()}


@app.get("/api/brain/memory")
async def brain_memory_get():
    return await asyncio.to_thread(_brain_memory)


@app.post("/api/brain/memory")
async def brain_memory_add(body: Dict[str, Any]):
    if not await asyncio.to_thread(memory.remember, str(body.get("fact") or "")):
        raise HTTPException(status_code=400, detail="Sage won't keep that: it is empty, or holds a phone number, email or link.")
    return await asyncio.to_thread(_brain_memory)


@app.put("/api/brain/memory/user")
async def brain_memory_user(body: Dict[str, Any]):
    if not await asyncio.to_thread(memory.set_user, str(body.get("text") or "")):
        raise HTTPException(status_code=400, detail="Sage won't keep that: it holds a phone number, email or link.")
    return await asyncio.to_thread(_brain_memory)


@app.delete("/api/brain/memory/{index}")
async def brain_memory_delete(index: int):
    if not await asyncio.to_thread(memory.forget, index):
        raise HTTPException(status_code=404, detail="No such fact.")
    return await asyncio.to_thread(_brain_memory)


@app.post("/api/speaker/say")
async def speaker_say(body: Dict[str, Any]):
    """Say a line now, or (no text) the welcome-home greeting. Ignores quiet hours."""
    if not speaker.has_output(speaker.get_settings()):
        raise HTTPException(status_code=400, detail="Plug in a USB sound card or pick a soundbar first.")
    text = str(body.get("text") or "").strip()[:500]
    if text:
        await speaker.speaker.say(text, "test")
    else:
        text = await speaker.speaker.greet("test")
    return {"success": True, "text": text}


@app.post("/api/voice/transcribe")
async def voice_transcribe(request: Request):
    """One spoken clip (the request body: WAV audio, 16 kHz mono) to text, on
    the Pi only (local_stt, never a cloud service). Headers: X-Audio-Seconds (its length), X-Voice-Mode ("wake" when it
    came from always-listening), X-Voice-Lang."""
    import voice_stt
    if request.headers.get(talk_api.HEADER):
        refused = talk_api.clip_refusal(request)       # Talk's own limits, before the body is read
        if refused:
            raise HTTPException(status_code=refused[0], detail=refused[1])
        try:
            audio = await talk_api.read_clip(request)  # and the byte cap holds while reading
        except talk_api.ClipTooBig:
            raise HTTPException(status_code=413, detail="That clip is too long.")
    else:
        audio = await request.body()
    try:
        seconds = float(request.headers.get("x-audio-seconds") or 0)
    except ValueError:
        seconds = 0.0
    try:
        text = await voice_stt.transcribe(
            audio, request.headers.get("content-type", ""), min(max(seconds, 0.0), 60.0),
            request.headers.get("x-voice-mode") == "wake", (request.headers.get("x-voice-lang") or "en")[:2].lower())
    except voice_stt.VoiceError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    return {"success": True, "text": text}


class VoiceCommandRequest(BaseModel):
    text: str


@app.post("/api/voice/command")
async def voice_command_endpoint(req: VoiceCommandRequest):
    """A spoken command the web app's own rules didn't take: tasks, music, the
    clock's screens and lights, volume, Work/Chill, the briefing (voice_assistant.py)."""
    import voice_assistant
    now = datetime.datetime.now(notifier._tz(notifier.get_prefs()))
    try:
        res = await voice_assistant.handle(req.text[:300], now)
    except claude_api.ApiError as e:
        return {"success": True, "handled": True, "ok": False, "say": f"Sage couldn't do that, sir: {e}"}
    if res.get("event") == "life-mode":
        state = _life_mode_state()
        await events.broadcast({"type": "LIFE_MODE", **{k: v for k, v in state.items() if k != "success"}})
    return res


@app.post("/api/speaker/announce")
async def speaker_announce(body: Dict[str, Any]):
    """Herald confirms a voice command that was just carried out. 400 when there is
    no speaker, so the browser can say it instead."""
    if not speaker.has_output(speaker.get_settings()):
        raise HTTPException(status_code=400, detail="No speaker is set up.")
    what = str(body.get("what") or "").strip()[:200]
    if not what:
        raise HTTPException(status_code=400, detail="What was done?")
    if body.get("verbatim"):
        await speaker.speaker.say(what, "command")
        return {"success": True, "text": what}
    text = await speaker.speaker.announce_command(what)
    return {"success": True, "text": text}


@app.post("/api/speaker/wifi")
async def speaker_wifi(body: Dict[str, Any]):
    try:
        await asyncio.to_thread(speaker.set_wifi, bool(body.get("on")))
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await speaker_state()


@app.post("/api/speaker/{action}")
async def speaker_action(action: str):
    if action == "connect":
        asyncio.ensure_future(speaker.speaker.ensure_connected())
    elif action == "disconnect":
        await speaker.speaker.disconnect()
    else:
        raise HTTPException(status_code=404, detail="Unknown action.")
    return await speaker_state()


# --- Spotify Connect on the soundbar (see spotify.py) ---
@app.get("/api/spotify")
async def spotify_state():
    return {"success": True, **(await asyncio.to_thread(spotify.connect.snapshot))}


@app.post("/api/spotify/settings")
async def spotify_settings(update: Dict[str, Any]):
    try:
        await asyncio.to_thread(spotify.save_settings, update)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    await spotify.connect.supervise()
    await spotify.connect.publish(force=True)
    return await spotify_state()


@app.post("/api/spotify/web/login")
async def spotify_web_login(body: Dict[str, Any]):
    """The Spotify page to open for "Connect library" (PKCE). The redirect must be registered in the developer app."""
    try:
        return {"success": True, "url": await asyncio.to_thread(spotify_web.login_url, str(body.get("redirect") or ""))}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/spotify/web/callback")
async def spotify_web_callback(code: str = "", state: str = "", error: str = ""):
    try:
        if error or not code:
            raise RuntimeError("Spotify did not allow it.")
        await asyncio.to_thread(spotify_web.finish_login, code, state)
        message = "Library connected. You can close this page."
    except RuntimeError as e:
        message = str(e)
    await spotify.connect.publish(force=True)
    return HTMLResponse(f"<!doctype html><meta name=viewport content='width=device-width'><body style='font:16px sans-serif;padding:2rem'><p>{html.escape(message)}</p><p><a href='/'>Back to Sage</a></p>")


@app.post("/api/spotify/web/disconnect")
async def spotify_web_disconnect():
    await asyncio.to_thread(spotify_web.disconnect)
    await spotify.connect.publish(force=True)
    return await spotify_state()


@app.post("/api/spotify/volume")
async def spotify_volume(body: Dict[str, Any]):
    try:
        await spotify.connect.set_volume(int(body.get("volume", 50)))
    except (ValueError, TypeError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await spotify_state()


@app.post("/api/spotify/shuffle")
async def spotify_shuffle(body: Dict[str, Any]):
    try:
        await spotify.connect.shuffle(bool(body.get("on")))
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await spotify_state()


@app.post("/api/spotify/call-over")
async def spotify_call_over():
    await room_music.room.call_over("asked")
    await speaker.speaker.call_over("asked")
    await spotify.connect.publish(force=True)
    return await spotify_state()


@app.post("/api/spotify/arrival-test")
async def spotify_arrival_test():
    """Play the arrival music now, as if you'd just walked in."""
    room = room_music.room
    if room.session and not room.session.done():
        raise HTTPException(status_code=409, detail="Arrival music is already playing.")
    room.last_arrival_at = time.time()
    room.session = asyncio.ensure_future(room._arrival(spotify.get_settings()))
    return await spotify_state()


@app.post("/api/spotify/{action}")
async def spotify_action(action: str):
    try:
        if action == "signout":
            await spotify.connect.sign_out()
        elif action == "restart":
            await spotify.connect.restart()
            spotify.connect.probe_later(10, "after restart")
        elif action == "diagnose":
            await spotify.connect.diagnose("asked")
        else:
            await spotify.connect.control(action)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await spotify_state()


# --- Desk clock (see desk/) ---
# LUMO's ESP32 clock as a screen and buttons for Sage. Off until SAGE_DESK=1.
@app.get("/api/desk")
def desk_status():
    from desk import run as desk_run
    return {"success": True, **desk_run.status(desk.ENABLED)}


def _desk_settings_response(saved: dict) -> dict:
    from desk import settings as desk_settings
    return {
        "success": True,
        "settings": saved,
        "choices": {
            "screens": list(desk_settings.SCREENS),
            "buttons": list(desk_settings.BUTTONS),
            "layers": list(desk_settings.LAYERS),
            "actions": list(desk_settings.ACTIONS),
            "clockStyles": list(desk_settings.CLOCK_STYLES),
            "lightModes": list(desk_settings.LIGHT_MODES),
            "alarmTones": list(desk_settings.ALARM_TONES),
        },
    }


@app.get("/api/desk/settings")
async def desk_settings_get():
    from desk import settings as desk_settings
    return _desk_settings_response(await asyncio.to_thread(desk_settings.load))


@app.put("/api/desk/settings")
async def desk_settings_put(update: Dict[str, Any]):
    from desk import run as desk_run
    try:
        saved = await desk_run.save_settings(update)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _desk_settings_response(saved)


@app.post("/api/desk/settings/reset")
async def desk_settings_reset():
    from desk import run as desk_run
    return _desk_settings_response(await desk_run.reset_settings())


class DeskPress(BaseModel):
    button: str


@app.post("/api/desk/press")
async def desk_press(req: DeskPress):
    """Press one of the clock's buttons from Sage, as if on the clock."""
    day_sense.activity()
    from desk import run as desk_run
    from desk import settings as desk_settings
    button = req.button.strip().upper()
    if button not in desk_settings.BUTTONS:
        raise HTTPException(status_code=400, detail=f"button must be one of: {', '.join(desk_settings.BUTTONS)}.")
    if not desk.ENABLED or not await desk_run.press(button):
        raise HTTPException(status_code=409, detail="The desk clock isn't running. Set SAGE_DESK=1 and restart Sage.")
    return {"success": True, "button": button, **desk_run.status(desk.ENABLED)}


# The LUMO page in Sage: alarms, the timer and stopwatch, and the clock itself.
def _desk_now() -> datetime.datetime:
    return datetime.datetime.now(notifier._tz(notifier.get_prefs()))


def _desk_running():
    from desk import run as desk_run
    if not desk.ENABLED or not desk_run.running():
        raise HTTPException(status_code=409, detail="The desk clock isn't running. Set SAGE_DESK=1 and restart Sage.")
    return desk_run


@app.get("/api/desk/alarms")
async def desk_alarms():
    from desk import alarm_store
    from desk.alarms import is_alarm
    now = _desk_now()
    items = await asyncio.to_thread(notifier.open_items)
    alarms = [alarm_store.describe(i, now.tzinfo) for i in items if is_alarm(i)]
    alarms.sort(key=lambda a: (a["time"], a["label"]))
    return {"success": True, "alarms": alarms}


@app.post("/api/desk/alarms")
async def desk_alarm_create(spec: Dict[str, Any]):
    from desk import alarm_store
    now = _desk_now()
    try:
        item, rev = await asyncio.to_thread(alarm_store.create, spec, now)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await events.broadcast(item_actions.change_event(rev, item["id"], alarm_store.SOURCE))
    return {"success": True, "alarm": alarm_store.describe(item, now.tzinfo)}


@app.put("/api/desk/alarms/{alarm_id}")
async def desk_alarm_update(alarm_id: str, spec: Dict[str, Any]):
    from desk import alarm_store
    now = _desk_now()
    try:
        saved = await asyncio.to_thread(alarm_store.update, alarm_id, spec, now, now.tzinfo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not saved:
        raise HTTPException(status_code=404, detail="No such alarm.")
    await events.broadcast(item_actions.change_event(saved[1], alarm_id, alarm_store.SOURCE))
    return {"success": True, "alarm": alarm_store.describe(saved[0], now.tzinfo)}


@app.delete("/api/desk/alarms/{alarm_id}")
async def desk_alarm_delete(alarm_id: str):
    from desk import alarm_store
    saved = await asyncio.to_thread(alarm_store.remove, alarm_id)
    if not saved:
        raise HTTPException(status_code=404, detail="No such alarm.")
    await events.broadcast(item_actions.change_event(saved[1], alarm_id, alarm_store.SOURCE))
    return {"success": True, "id": alarm_id}


class DeskAction(BaseModel):
    action: str
    seconds: int = 0
    label: str = ""
    tone: str = ""
    volume: int = 0


@app.post("/api/desk/ringing")
async def desk_ringing(req: DeskAction):
    """Snooze or stop the alarm ringing on the clock."""
    desk_run = _desk_running()
    if req.action not in ("snooze", "stop"):
        raise HTTPException(status_code=400, detail="action must be snooze or stop.")
    if not await desk_run.ringing(req.action):
        raise HTTPException(status_code=409, detail="No alarm is ringing.")
    return {"success": True, **desk_run.status(desk.ENABLED)}


@app.post("/api/desk/timer")
async def desk_timer(req: DeskAction):
    """start (seconds, label), pause, resume, add (seconds) or cancel."""
    desk_run = _desk_running()
    try:
        await desk_run.timer(req.action, req.seconds, req.label)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"success": True, **desk_run.status(desk.ENABLED)}


# The Talk app's alarms and timers (talk_api.py). The page runs them itself, as the
# web app does, but a Talk token opens only /api/talk/*, so these narrow routes wrap
# the same handlers as /api/desk/alarms, /timer and /ringing and give back no more
# than the page needs (the clock's status holds its token, so it is never returned).
@app.get("/api/talk/alarm")
async def talk_alarms():
    return await desk_alarms()


@app.post("/api/talk/alarm")
async def talk_alarm_create(spec: Dict[str, Any]):
    res = await desk_alarm_create(spec)
    time = (res.get("alarm") or {}).get("time")
    if time:
        talk_api.herald_announce(f"alarm set for {talk_api._clock12(time)}")
    return res


@app.put("/api/talk/alarm/{alarm_id}")
async def talk_alarm_update(alarm_id: str, spec: Dict[str, Any]):
    return await desk_alarm_update(alarm_id, {k: v for k, v in spec.items() if k == "enabled"})


@app.delete("/api/talk/alarm/{alarm_id}")
async def talk_alarm_delete(alarm_id: str):
    return await desk_alarm_delete(alarm_id)


@app.post("/api/talk/timer")
async def talk_timer(req: DeskAction):
    await desk_timer(req)
    if req.action in ("start", "add") and req.seconds > 0:
        talk_api.herald_announce(f"timer set for {talk_api.span_words(req.seconds)}" if req.action == "start"
                                 else f"{talk_api.span_words(req.seconds)} added to the timer")
    return {"success": True}


@app.get("/api/talk/ring")
async def talk_ringing_now():
    st = _desk_running().status(desk.ENABLED)
    return {"success": True, "ringing": bool((st.get("state") or {}).get("ringing"))}


@app.post("/api/talk/ring")
async def talk_ring(req: DeskAction):
    await desk_ringing(req)
    return {"success": True}


async def _talk_after_device(result: dict) -> None:
    state = _life_mode_state()
    await events.broadcast({"type": "LIFE_MODE", **{k: v for k, v in state.items() if k != "success"}})


talk_api.after_device = _talk_after_device


async def _siri_client(cmd: dict) -> str:
    """The clock's alarm and timer commands, run here for the Siri shortcut (the web app and Talk run them in the page)."""
    name = cmd["intent"]
    try:
        if name == "alarm_set":
            res = await desk_alarm_create({"time": cmd["time"], "days": cmd["days"], "label": cmd["label"] or "Alarm", "enabled": True})
            return f"Alarm set for {talk_api._clock12(res['alarm']['time'])}."
        if name in ("alarm_cancel", "alarm_off", "alarm_on"):
            alarms = (await desk_alarms())["alarms"]
            want = cmd.get("time")
            hit = [a for a in alarms if not want or a["time"] == want]
            if want and not hit:                       # "the 7 alarm" with no am/pm: either side of the day
                h, m = (int(x) for x in want.split(":"))
                hit = [a for a in alarms if int(a["time"][3:5]) == m and int(a["time"][:2]) % 12 == h % 12]
            if not hit:
                return f"I couldn't find an alarm at {talk_api._clock12(want)}." if want else "You have no alarms."
            if not want and not cmd.get("all") and len(hit) > 1:
                return 'Which alarm? Say the time, like "cancel the 7 AM alarm".'
            for a in hit:
                if name == "alarm_cancel":
                    await desk_alarm_delete(a["id"])
                else:
                    await desk_alarm_update(a["id"], {"enabled": name == "alarm_on"})
            what = talk_api._clock12(hit[0]["time"]) + " alarm" if len(hit) == 1 else f"{len(hit)} alarms"
            return f"Cancelled the {what}." if name == "alarm_cancel" else f"The {what} {'is' if len(hit) == 1 else 'are'} {'on' if name == 'alarm_on' else 'off'}."
        if name == "ring":
            if not (_desk_running().status(desk.ENABLED).get("state") or {}).get("ringing"):
                return "Nothing is ringing."
            await desk_ringing(DeskAction(action=cmd["action"]))
            return "Snoozed." if cmd["action"] == "snooze" else "Stopped."
        if name == "alarm_list":
            alarms = (await desk_alarms())["alarms"]
            if not alarms:
                return "You have no alarms."
            names = ", ".join(talk_api._clock12(a["time"]) + ("" if a.get("enabled", True) else " (off)") for a in alarms[:5])
            return f"You have {len(alarms)} alarm{'s' if len(alarms) > 1 else ''}: {names}."
        if name in ("timer_start", "timer_add"):
            await desk_timer(DeskAction(action="start" if name == "timer_start" else "add", seconds=cmd["seconds"]))
            return f"Timer set for {talk_api.span_words(cmd['seconds'])}." if name == "timer_start" else f"Added {talk_api.span_words(cmd['seconds'])}."
        await desk_timer(DeskAction(action=cmd["action"]))
        return {"cancel": "Timer cancelled.", "pause": "Timer paused."}.get(cmd["action"], "Timer running.")
    except HTTPException as e:
        return str(e.detail)
    except Exception as e:
        return f"The clock didn't answer: {e}"


@app.post("/api/desk/stopwatch")
async def desk_stopwatch(req: DeskAction):
    """start, pause, lap or reset."""
    desk_run = _desk_running()
    try:
        await desk_run.stopwatch(req.action)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"success": True, **desk_run.status(desk.ENABLED)}


@app.post("/api/desk/device")
async def desk_device(req: DeskAction):
    """identify (flash and knock), restart, or tone (hear an alarm sound)."""
    from desk.alarms import TONES
    desk_run = _desk_running()
    if req.action == "tone" and req.tone and req.tone not in TONES:
        raise HTTPException(status_code=400, detail=f"tone must be one of: {', '.join(TONES)}.")
    try:
        sent = await desk_run.device(req.action, req.tone, max(0, min(100, req.volume)))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not sent:
        raise HTTPException(status_code=409, detail="The clock isn't connected.")
    return {"success": True, **desk_run.status(desk.ENABLED)}


class DeskFirmware(BaseModel):
    action: str  # check, install, update (check, then install), hold or release
    version: Optional[str] = None  # install: this listed build (older ones too)
    sha: Optional[str] = None      # ...this rebuild of it


@app.post("/api/desk/firmware")
async def desk_firmware(req: DeskFirmware):
    """Firmware updates over Wi-Fi (desk/ota.py): check GitHub now, or install the newest build now."""
    desk_run = _desk_running()
    try:
        problem = await desk_run.firmware(req.action, req.version or "", req.sha or "")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if problem and req.action in ("install", "update", "hold"):
        raise HTTPException(status_code=409, detail=problem)
    return {"success": True, **desk_run.status(desk.ENABLED)}


# The depth face (desk/depth.py): a photo with the time behind the person.
# LUMO shows it when the Depth face is picked (firmware 2.9).
class DepthPhoto(BaseModel):
    image: str  # a data URL or bare base64


def _depth_describe() -> dict:
    from desk import depth
    from desk import settings as desk_settings
    hour24 = bool(desk_settings.load().get("clock", {}).get("hour24", True))
    return {"success": True, "depth": depth.describe(_desk_now(), hour24)}


@app.get("/api/desk/depth")
async def desk_depth_get():
    return await asyncio.to_thread(_depth_describe)


@app.post("/api/desk/depth/photo")
async def desk_depth_photo(req: DepthPhoto):
    """A new photo: cut out the person (a few seconds on the Pi; the very first
    time also downloads the model) and keep both."""
    from desk import depth
    if len(req.image) > 20_000_000:
        raise HTTPException(status_code=413, detail="That photo is too big. Try one under 15 MB.")

    def work():
        photo = depth.decode_upload(req.image)
        mask, error = depth.cut_out(photo)  # a failed cutout keeps the photo and says why
        if error:
            print(f"Depth cutout failed: {error}")
        depth.set_photo(photo, mask, _desk_now(), error)
        return _depth_describe()

    try:
        out = await asyncio.to_thread(work)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _depth_to_clock()
    return out


@app.post("/api/desk/depth/cutout")
async def desk_depth_cutout():
    """Cut out the person again from the kept photo, e.g. after installing rembg."""
    from desk import depth
    try:
        out = await asyncio.to_thread(lambda: (depth.retry_cutout(_desk_now()), _depth_describe())[1])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _depth_to_clock()
    return out


async def _depth_to_clock() -> None:
    """Show the change on LUMO straight away if its depth face is up."""
    if desk.ENABLED:
        from desk import run as desk_run
        await desk_run.depth_changed()


@app.put("/api/desk/depth")
async def desk_depth_put(change: Dict[str, Any]):
    from desk import depth
    try:
        await asyncio.to_thread(depth.update, change)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _depth_to_clock()
    return await asyncio.to_thread(_depth_describe)


@app.delete("/api/desk/depth")
async def desk_depth_delete():
    from desk import depth
    await asyncio.to_thread(depth.clear)
    await _depth_to_clock()  # the ring may have been following the photo
    return await asyncio.to_thread(_depth_describe)


# --- Gallery photos (see desk/gallery.py) ---

@app.get("/api/desk/gallery/photos")
async def desk_gallery_photos():
    from desk.gallery import PHOTOS_DIR, MAX_GALLERY_BYTES
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    photos = []
    total = 0
    for f in sorted(PHOTOS_DIR.iterdir()):
        if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp"):
            sz = f.stat().st_size
            photos.append({"name": f.name, "size": sz})
            total += sz
    return {"photos": photos, "usedBytes": total, "capBytes": MAX_GALLERY_BYTES}


@app.post("/api/desk/gallery/photos")
async def desk_gallery_photo_upload(body: Dict[str, Any]):
    import base64 as b64
    from desk.gallery import PHOTOS_DIR, save_photo
    name = body.get("name") or "photo.jpg"
    name = "".join(c for c in name if c.isalnum() or c in ".-_ ").strip() or "photo.jpg"
    data_str = body.get("data") or ""
    if "," in data_str:
        data_str = data_str.split(",", 1)[1]
    content = b64.b64decode(data_str)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Photo must be under 10 MB.")
    dest = await asyncio.to_thread(save_photo, content, name, PHOTOS_DIR)
    return {"name": dest.name, "size": dest.stat().st_size}


@app.post("/api/desk/gallery/photos/upload")
async def desk_gallery_photo_upload_file(file: UploadFile = File(...)):
    """Multipart upload for iOS Shortcuts and other automation tools."""
    from desk.gallery import PHOTOS_DIR, save_photo
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Photo must be under 10 MB.")
    name = (file.filename or "photo.jpg").strip()
    name = "".join(c for c in name if c.isalnum() or c in ".-_ ").strip() or "photo.jpg"
    dest = await asyncio.to_thread(save_photo, content, name, PHOTOS_DIR)
    return {"name": dest.name, "size": dest.stat().st_size}


@app.delete("/api/desk/gallery/photos/{name}")
async def desk_gallery_photo_delete(name: str):
    from desk.gallery import PHOTOS_DIR
    target = PHOTOS_DIR / name
    if not target.exists() or not target.is_file() or target.parent != PHOTOS_DIR:
        raise HTTPException(status_code=404, detail="Photo not found.")
    await asyncio.to_thread(target.unlink)
    return {"deleted": name}


@app.post("/api/desk/gallery/preview")
async def desk_gallery_preview():
    """Show the next gallery slide on the clock now (for testing)."""
    from desk import run as desk_run
    if not desk.ENABLED or desk_run.desk is None:
        raise HTTPException(status_code=400, detail="The desk clock is off.")
    g = desk_run.desk.gallery
    if not g.active:
        g.configure(desk_run.desk.settings.get("gallery", {}))
        g.start()
    await g.show_current()
    return {"slide": g.index, "total": len(g.slides)}


# --- Claude's access (claude_api.py), off until SAGE_CLAUDE_TOKEN is set ---
def _claude_today() -> datetime.date:
    return datetime.datetime.now(notifier._tz(notifier.get_prefs())).date()


async def _claude_apply(operations: list) -> dict:
    return await apply_operations(ProcessOperationsRequest(operations=operations), claude_api.CLIENT_ID)


async def _claude_quick_add(text: str) -> dict:
    return await quick_add_endpoint(QuickAddRequest(text=text, source=claude_api.CLIENT_ID))


def _clock_status() -> dict:
    from desk import run as desk_run
    return desk_run.status(desk.ENABLED)


def _depth_status() -> dict:
    from desk import depth
    meta = depth.load()
    return {"hasPhoto": meta["hasPhoto"], "cutout": meta["cutout"], "cutoutError": meta.get("cutoutError"),
            "cutoutProblem": depth.cutout_problem(), "updatedAt": meta.get("updatedAt")}


def _slide_maker_status() -> dict:
    state = posts.status()
    return {"ready": state["ready"], "problems": state["problems"], "waiting": state["queued"], "emailReady": state["emailReady"]}


def _reel_maker_status() -> dict:
    state = reels.status()
    return {"ready": state["ready"], "problems": state["problems"], "voiceReady": state["voiceReady"],
            "voiceProblem": state["voiceProblem"], "timing": state["timing"], "waiting": state["queued"],
            "emailReady": state["emailReady"], "postedCleanup": posted_cleanup.totals(),
            "contentArchive": content_archive.health()}


def _day_sense_view() -> dict:
    return speaker.speaker.day_view()


def _claude_health() -> dict:
    return system_health.report(
        DB_PATH,
        web_app=(DIST_DIR / "index.html").is_file(),
        auth=bool(API_SECRET),
        password_gate=access_gate.enabled,
        radar_enabled=radar.ENABLED,
        backups=backup.status,
        phone=lambda: {**phone_link.link.snapshot(), "lifeMode": life_mode.current()},
        clock=_clock_status,
        depth_face=_depth_status,
        slide_maker=_slide_maker_status,
        reel_maker=_reel_maker_status,
        diagnostics=diagnostics.health_summary,
        storage=data_dir.status,
        day_sense=_day_sense_view,
    )


claude_api.connect(DB_PATH, SYNC_TABLES, _claude_apply, _claude_quick_add, _claude_today, _claude_health,
                   logs=logstore.read, drops=drop, posts=posts, diagnostics=diagnostics, reels=reels)
app.include_router(claude_api.router)
app.include_router(claude_api.mcp_router)

# Printers and printing notes (printing.py): CUPS on the Pi.
app.include_router(printing.router)

# Radar's headlines and prices (radar.py): cache tables in the same database.
radar.connect(DB_PATH)
app.include_router(radar.router)


async def _radar_apply(operations: list) -> dict:
    return await apply_operations(ProcessOperationsRequest(operations=operations), radar_research.SOURCE)


radar_research.connect(
    DB_PATH, _radar_apply, events.broadcast,
    lambda: datetime.datetime.now(notifier._tz(notifier.get_prefs())),
)
app.include_router(radar_research.router)

# Radar's Markets board (markets.py): a year of daily closes per symbol, and why things moved.
markets.connect(DB_PATH, events.broadcast)
app.include_router(markets.router)

# Radar Lab (sparks.py): each morning's business-idea sparks, matched to My edge.
sparks.connect(DB_PATH, events.broadcast)
app.include_router(sparks.router)

# Sage Talk (talk_api.py): the phone app's sign-in token, Pi-only and never in SYNC_TABLES.
talk_api.connect(DB_PATH)
app.include_router(talk_api.router)

# Radar industry search (industry.py): type an industry, get a full brief.
industry.connect(DB_PATH, events.broadcast)
app.include_router(industry.router)

# Posts (posts.py): paste a script, the Pi draws the carousel slides and emails when done.
posts.connect(DB_PATH, events.broadcast, claude_api.create_record, claude_api.update_record, claude_api._find)
app.include_router(posts.router)
import brand_logo  # noqa: E402
app.include_router(brand_logo.router)   # a commercial project's logo, stored exactly as uploaded


def media_allowed(request) -> bool:
    """Who may load /media/posts/ files without a token: the same people as
    the rest of Sage (anyone, when neither a key nor a password is set)."""
    if not API_SECRET and not access_gate.enabled:
        return True
    return logged_in(request) or bool(API_SECRET and key_matches(request_key(request)))


posts.set_media_auth(media_allowed)

# Reels (reels.py): a script (and your voice-over) in, a 1080x1920 reel out, on the same engine as Posts.
reels.connect(DB_PATH)
app.include_router(reels.router)

# Recorder (recorder.py): record audio from a USB microphone, play back and transcribe.
recorder.connect(DB_PATH)
app.include_router(recorder.router)

# Social (social.py): each content project's Instagram numbers, pulled daily.
# Pi-only tables and the token never leave the Pi, so they stay out of SYNC_TABLES.
social.connect(DB_PATH)


@app.exception_handler(social.SocialError)
async def _social_error(request: Request, exc: social.SocialError):
    return JSONResponse(status_code=exc.status, content={"success": False, "detail": str(exc)})


app.include_router(social.router)

# Drop (drop.py): temporary public links for HTML reports and small sites.
drop.connect(DB_PATH)
printdrop.connect(DB_PATH)
app.include_router(printdrop.router)

# Trusted devices (passkeys.py): credential ids and public keys, Pi-only and
# never in SYNC_TABLES, so they don't sync to LUMO or any other device.
passkeys.connect(DB_PATH)
app.include_router(drop.router)


if (DIST_DIR / "index.html").is_file():
    # Hashed /assets/ files are cached for a year and sent pre-compressed (web_files.py).
    app.mount("/", WebFiles(directory=str(DIST_DIR), html=True), name="web")
else:
    print(f"No built web app at {DIST_DIR}; run `npm run build` in the repo root to serve it here.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("SAGE_BIND", "127.0.0.1"), port=8000)


