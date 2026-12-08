"""
Posts: paste or upload a script, the Pi draws the Instagram carousel, and an
email says when it is done.

The slide maker is the Auto Content engine, copied into content_engine/ and run
as a separate process (python -m autocontent run), so its Chromium never lives
inside the Sage server. One post is drawn at a time. No AI is involved: the
script is built exactly as written (see content_engine/POST_FORMAT.md) and a
code-only audit checks the result.

  POST /api/posts/check      check a script, with line numbers, no drawing
  POST /api/posts            save a script and queue the drawing
  GET  /api/posts            recent posts + whether the slide maker is ready
  GET  /api/posts/{id}       one post: progress log, slides, caption, audit
  POST /api/posts/{id}/rerender, /posted, /send ; DELETE /api/posts/{id}
  GET  /api/posts/{id}/slides/{n}.png (or .jpg for sharing), /zip, /qr.svg
  GET  /media/posts/{id}/{thumb|preview|full|png}/slide_NN.{jpg|png}, /media/posts/{id}/zip/post.zip
       the finished files, served straight off disk like a media server (see
       "Media files" below): made once when drawing ends, cached for a year,
       resumable, and ?download=<name> saves instead of showing.

Posts live in a Pi-only table; the PNGs live in sage_posts/<id>/ next to the
database (so they are in the nightly backup, and never sync to other devices).
A post can belong to a project that has Use Auto Content switched on: it then
appears there as a normal task that moves Script > Ready > Posted.
"""

import asyncio
import datetime
import hashlib
import hmac
import io
import secrets
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

import instagram_link
import item_shape
import logstore
import lowprio
import notifier
import posted_cleanup
import posts_copies

DB_PATH = "sage_sync.db"
ENGINE_DIR = Path(__file__).resolve().parent / "content_engine"
POSTS_DIR = notifier.DATA_DIR / "sage_posts"
STYLES = ("grid_pill", "beige_grain", "studio")
BRAND_LOGOS_DIR = notifier.DATA_DIR / "sage_brand_logos"   # <projectId>/logo-<v>.<ext>: read only here, never changed (see project logo routes)
PICTURES_DIR = notifier.DATA_DIR / "sage_post_pictures"   # uploaded pictures, kept per post; copied into the draw folder each draw
PICTURE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
MAX_PICTURE_BYTES = 15 * 1024 * 1024
MAX_PICTURES = 20
PICTURE_USED = re.compile(r"PICTURE USED:\s*(.+)$")
FORMATS = ("portrait", "square")
MAX_SCRIPT = 60_000          # characters
MAX_QUEUE = 5                # posts waiting or drawing at once
RENDER_TIMEOUT = 900         # seconds; a Pi 5 needs about 30
KEEP = 100                   # posts kept
LOG_LINES = 120
THUMB_WIDTH = 420
EMAIL_THUMBS = 10

_broadcast: Optional[Callable[[dict], Awaitable[None]]] = None
_create_record: Optional[Callable[..., Awaitable[dict]]] = None
_update_record: Optional[Callable[..., Awaitable[dict]]] = None
_find_record: Optional[Callable[[str, str], Optional[dict]]] = None
_lock = asyncio.Lock()
_tasks: set = set()

PROGRESS = re.compile(r"^\[\s*([\d.]+)s \|\s*\+([\d.]+)s\]\s*(.*)$")
SLIDE_STEP = re.compile(r"Rendering slide (\d+) of (\d+)")


# --- This week's slides, kept hot in RAM ---
#
# The Pi has memory to spare but can read its slides off a slow USB drive, so
# the first open of a post waits while a dozen images come off the disk. We
# keep this week's slide images in a bounded in-process cache: served straight
# from RAM, so reads never touch the drive. Older posts aren't cached -- they
# stay on disk and load on demand ("this week ready, older waits in storage").
#
# The cache holds the small derived images the Posts page actually fetches
# (540 px previews and the share JPEGs) plus the full PNGs, all keyed by post.
# It is capped by size (SAGE_HOT_CACHE_MB, default 150 MB) and evicts least-
# recently-used entries first; set it to 0 to turn the cache off entirely.


def _hot_days() -> int:
    """Posts newer than this many days are kept hot; 0 disables the window."""
    try:
        return max(0, int(float(os.getenv("SAGE_HOT_DAYS", "7"))))
    except (TypeError, ValueError):
        return 7


def _hot_cap_bytes() -> int:
    try:
        return max(0, int(float(os.getenv("SAGE_HOT_CACHE_MB", "150")))) * 1024 * 1024
    except (TypeError, ValueError):
        return 150 * 1024 * 1024


class HotImageCache:
    """A thread-safe, size-bounded LRU cache of image bytes.

    FastAPI serves these images from its sync threadpool, so every method is
    guarded by a lock. Entries are keyed ``"<post_id>/<kind>/<n>"`` so a whole
    post can be dropped at once when it is remade or deleted.
    """

    def __init__(self, cap_bytes: int):
        self.cap = cap_bytes
        self._store: "OrderedDict[str, bytes]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Optional[bytes]:
        with self._lock:
            data = self._store.get(key)
            if data is None:
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return data

    def put(self, key: str, data: bytes) -> None:
        if self.cap <= 0 or not data or len(data) > self.cap:
            return
        with self._lock:
            old = self._store.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            self._store[key] = data
            self._bytes += len(data)
            while self._bytes > self.cap and self._store:
                _, evicted = self._store.popitem(last=False)
                self._bytes -= len(evicted)

    def invalidate(self, post_id: str) -> None:
        prefix = f"{post_id}/"
        with self._lock:
            for key in [k for k in self._store if k.startswith(prefix)]:
                self._bytes -= len(self._store.pop(key))

    def stats(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._store),
                "bytes": self._bytes,
                "capBytes": self.cap,
                "hits": self.hits,
                "misses": self.misses,
            }


_hot = HotImageCache(_hot_cap_bytes())


def _hot_key(post_id: str, kind: str, n: int) -> str:
    return f"{post_id}/{kind}/{n}"


def _is_fresh(post: dict) -> bool:
    """True while a post is young enough to keep its slides hot in RAM."""
    days = _hot_days()
    if days == 0:
        return True
    created = str(post.get("createdAt") or "")
    try:
        when = datetime.datetime.strptime(created[:19], "%Y-%m-%dT%H:%M:%S")
        when = when.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return False
    age = datetime.datetime.now(datetime.timezone.utc) - when
    return age <= datetime.timedelta(days=days)


def _serve_file(post: dict, path: Path, kind: str, n: int, media_type: str) -> Response:
    """Serve an image from RAM when its post is in this week's window, reading
    the file (and caching it) only on the first miss. Older posts are streamed
    straight off disk and never fill the cache."""
    headers = {"Cache-Control": "private, max-age=86400"}
    if _hot.cap <= 0 or not _is_fresh(post):
        return FileResponse(path, media_type=media_type, headers=headers)
    key = _hot_key(post["id"], kind, n)
    data = _hot.get(key)
    if data is None:
        try:
            data = path.read_bytes()
        except OSError:
            return FileResponse(path, media_type=media_type, headers=headers)
        _hot.put(key, data)
    return Response(data, media_type=media_type, headers=headers)


def warm_cache() -> None:
    """Fill the cache with this week's slides in the background, at low
    priority so it never slows the boot. Runs once, shortly after start."""
    if _hot.cap <= 0:
        return
    try:
        os.nice(15)
    except (OSError, AttributeError):
        pass
    time.sleep(8)  # let the server finish coming up first
    loaded = warmed_bytes = 0
    try:
        posts = [p for p in recent(limit=0) if _is_fresh(p)]
    except Exception as e:  # a cold cache is never worth crashing a thread over
        logstore.warn("posts", f"Couldn't list posts to warm the cache: {e}")
        return
    for summary_row in posts:
        post = get(summary_row["id"])
        if not post:
            continue
        try:
            prepare_copies(post)  # make the preview/share JPEGs if missing
        except Exception:
            pass
        for n in range(1, len(post.get("slides") or []) + 1):
            for kind, maker, mt in (
                ("preview", preview_jpeg, "image/jpeg"),
                ("share", share_jpeg, "image/jpeg"),
                ("png", slide_path, "image/png"),
            ):
                if warmed_bytes >= _hot.cap:
                    break
                try:
                    path = maker(post, n) if kind != "png" else slide_path(post, n)
                except Exception:
                    path = None
                if not path or not Path(path).is_file():
                    continue
                try:
                    data = Path(path).read_bytes()
                except OSError:
                    continue
                _hot.put(_hot_key(post["id"], kind, n), data)
                warmed_bytes += len(data)
                loaded += 1
        if warmed_bytes >= _hot.cap:
            break
    logstore.info(
        "posts",
        f"Warmed {loaded} slide images ({warmed_bytes // 1024} KB) for {len(posts)} recent posts into RAM",
    )


def _utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(db_path: str, broadcast=None, create_record=None, update_record=None, find_record=None) -> None:
    global DB_PATH, _broadcast, _create_record, _update_record, _find_record
    DB_PATH, _broadcast = db_path, broadcast
    _create_record, _update_record, _find_record = create_record, update_record, find_record
    POSTS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, created_at TEXT, status TEXT, payload TEXT)")
    # A post that was being drawn when the server stopped will never finish now.
    for post_id, payload in conn.execute("SELECT id, payload FROM posts").fetchall():
        post = json.loads(payload)
        if post.get("status") in ("queued", "running"):
            post.update(status="failed", error="Sage restarted while this was being made. Press Make again.")
            conn.execute("UPDATE posts SET status = ?, payload = ? WHERE id = ?", (post["status"], json.dumps(post), post_id))
    conn.commit()
    conn.close()
    # No boot-time warming any more: the app now loads the finished files from
    # /media/posts/ (plain files, which the OS keeps in its own page cache), so
    # reading a week of full-size slides into RAM at boot only cost disk time.
    # warm_cache() stays for anyone who wants it (SAGE_POSTS_WARM=1).
    if _hot.cap > 0 and os.getenv("SAGE_POSTS_WARM", "0") == "1":
        threading.Thread(target=warm_cache, name="posts-warm-cache", daemon=True).start()


# --- Storage ---

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def save(post: dict) -> None:
    _write((post["id"], post["createdAt"], post["status"], json.dumps(post)))


async def save_async(post: dict) -> None:
    """save() for code on the event loop: the post is turned into JSON here, so
    nothing changes it mid-write, and the write itself runs on a thread, so a
    busy database can't freeze every other request while it waits."""
    await asyncio.to_thread(_write, (post["id"], post["createdAt"], post["status"], json.dumps(post)))


def _write(row: tuple) -> None:
    conn = _db()
    try:
        conn.execute("INSERT OR REPLACE INTO posts (id, created_at, status, payload) VALUES (?, ?, ?, ?)", row)
        old = conn.execute("SELECT id FROM posts WHERE id NOT IN (SELECT id FROM posts ORDER BY created_at DESC LIMIT ?)", (KEEP,)).fetchall()
        for row in old:
            shutil.rmtree(POSTS_DIR / row["id"], ignore_errors=True)
        conn.execute("DELETE FROM posts WHERE id NOT IN (SELECT id FROM posts ORDER BY created_at DESC LIMIT ?)", (KEEP,))
        conn.commit()
    finally:
        conn.close()


def get(post_id: str) -> Optional[dict]:
    if not re.fullmatch(r"[0-9a-f]{12}", post_id or ""):
        return None
    conn = _db()
    try:
        row = conn.execute("SELECT payload FROM posts WHERE id = ?", (post_id,)).fetchone()
    finally:
        conn.close()
    return json.loads(row["payload"]) if row else None


def recent(project_id: str = "", limit: int = 60, archived: bool = False) -> List[dict]:
    conn = _db()
    try:
        rows = conn.execute("SELECT payload FROM posts ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        post = json.loads(row["payload"])
        if project_id and post.get("projectId") != project_id:
            continue
        # Rejected posts are kept in the archive (script stays, slides gone); the main list shows
        # live posts only, and ?archived=true shows the archive instead.
        if bool(post.get("archived")) != bool(archived):
            continue
        out.append(summary(post))
        if limit and len(out) >= limit:
            break
    return out


# Fields the list row never needs: the heavy or per-slide parts. The app loads
# the full post (GET /api/posts/{id}) when you open one.
_ROW_DROP = ("script", "log", "caption", "slides", "auditNote")


def summary(post: dict) -> dict:
    """The list row: light metadata only (title, status, counts, stage).
    The script, log, caption and the per-slide list are left for the open view;
    slide images are served from disk only when a post is opened."""
    keep = {k: v for k, v in post.items() if k not in _ROW_DROP}
    keep["captionStart"] = (post.get("caption") or "")[:140]
    keep["slides"] = []  # kept for the Post type; filled in by the open view
    keep["media"] = media_info(post)
    keep.setdefault("review", "pending")
    keep.setdefault("archived", False)
    return keep


async def _announce(post: dict) -> None:
    if _broadcast:
        try:
            await _broadcast({
                "type": "POST_PROGRESS", "id": post["id"], "status": post["status"],
                "done": post.get("progress", {}).get("done", 0), "total": post.get("progress", {}).get("total", 0),
            })
        except Exception:
            pass


# --- Is the slide maker ready? ---

def _playwright_browser_present() -> bool:
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / ".cache" / "ms-playwright")
    return root.is_dir() and any(root.glob("chromium*"))


def status() -> dict:
    """What the New post screen needs to know before it offers Make."""
    import importlib.util
    problems = []
    if not (ENGINE_DIR / "src" / "autocontent").is_dir():
        problems.append("The slide engine (content_engine/) is missing from this install.")
    for module, hint in (("playwright", "playwright"), ("jinja2", "jinja2"), ("numpy", "numpy"), ("PIL", "pillow")):
        if importlib.util.find_spec(module) is None:
            problems.append(f"Python module {hint} is not installed (pip install -r requirements.txt).")
    explicit = os.environ.get("AUTOCONTENT_CHROMIUM", "").strip()
    if explicit and not Path(explicit).exists():
        problems.append(f"AUTOCONTENT_CHROMIUM points at {explicit}, which doesn't exist.")
    elif not explicit and not _playwright_browser_present():
        system = shutil.which("chromium") or shutil.which("chromium-browser")
        if not system:
            problems.append("No Chromium found. Run: playwright install chromium (or sudo apt install chromium).")
    prefs = notifier.get_prefs()
    link = notifier._app_link()
    try:
        import segno  # noqa: F401
        qr = True
    except ImportError:
        qr = False
    return {
        "ready": not problems,
        "problems": problems,
        "styles": list(STYLES),
        "formats": list(FORMATS),
        "emailReady": notifier.email_ready(prefs),
        "emailOn": bool(prefs["email"].get("postReady", True)),
        "emailTo": prefs["email"].get("to") or "",
        "link": link,
        "secureLink": link.startswith("https://"),
        "qr": qr,
        "queued": queue_length(),
        "maxScript": MAX_SCRIPT,
        "pictureSources": picture_sources(),
        "hotCache": _hot.stats(),
        "engine": engine_limits(),
    }


def engine_limits() -> dict:
    """How the slide engine is kept from slowing the app (for sage_health)."""
    io = lowprio.io_priority_value()
    return {
        "nice": ENGINE_NICE,
        "ioPriority": "off" if io is None else ("idle" if io >> 13 == 3 else f"best-effort {io & 7}"),
        "ioScheduler": lowprio.io_scheduler(str(POSTS_DIR if POSTS_DIR.exists() else POSTS_DIR.parent)),
        "maxMemoryMb": _max_engine_mb(),
    }


def queue_length() -> int:
    conn = _db()
    try:
        return conn.execute("SELECT COUNT(*) FROM posts WHERE status IN ('queued', 'running')").fetchone()[0]
    finally:
        conn.close()


# --- Checking a script ---

def _engine_on_path() -> None:
    src = str(ENGINE_DIR / "src")
    if src not in sys.path:
        sys.path.insert(0, src)


_IMAGE_LINE = re.compile(r"^\s*(?:image|photo|picture)\s*:\s*(.+?)\s*$", re.I | re.M)


_ITEM_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:item|product)\s*:\s*([^|\n]+?)\s*\|", re.I | re.M)


def picture_names(script: str) -> List[str]:
    """File names a script asks for with image:/photo:/picture: lines and shop `item: file.jpg | Name | ...` lines
    (bare names only, no links, no search phrases), in order of appearance, once each."""
    out: List[str] = []
    hits = [(m.start(), m.group(1)) for m in _IMAGE_LINE.finditer(script or "")]
    hits += [(m.start(), m.group(1)) for m in _ITEM_LINE.finditer(script or "") if Path(m.group(1).strip()).suffix.lower() in PICTURE_EXTS]
    for _, found in sorted(hits):
        ref = found.strip().strip("\"'<>")
        if not ref or "/" in ref or "\\" in ref or re.match(r"^[a-z]+:", ref, re.I) or ref.lower().startswith("www."):
            continue
        if Path(ref).suffix.lower() not in PICTURE_EXTS and "." in ref:
            continue
        if ref.lower() not in {n.lower() for n in out}:
            out.append(ref)
    return out


def uploaded_names(post_id: str) -> List[str]:
    d = PICTURES_DIR / post_id
    return sorted(p.name for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def _match_picture(want: str, names: List[str]) -> Optional[str]:
    """The uploaded file a script name means: same name, any case, extension optional."""
    w = want.lower()
    stem = Path(want).stem.lower() if Path(want).suffix.lower() in PICTURE_EXTS else w
    for n in names:
        if n.lower() == w or Path(n).stem.lower() == stem:
            return n
    return None


def check(script: str, pictures: Optional[List[str]] = None) -> dict:
    """Parse the script the way the engine will: every error and warning with its
    line and slide number, plus the slides, caption and hashtags it found."""
    _engine_on_path()
    from autocontent.spec import parse_post  # the engine's own parser (posts, with explainer objects and diagrams)
    spec = parse_post(script, base_dir=str(ENGINE_DIR), require_marker=False)
    issues = [{
        "severity": i.severity, "code": i.code, "message": i.message, "line": i.line,
        "slide": i.slide, "hint": i.hint or "",
    } for i in spec.issues]
    slides = []
    for n, s in enumerate(spec.slides, start=1):
        slides.append({
            "n": n, "type": s.get("type"),
            "title": str(s.get("headline") or s.get("number") or s.get("body") or s.get("image") or "")[:90],
        })
    meta = dict(spec.meta or {})
    wanted = picture_names(script)
    if pictures is not None:
        have = list(pictures)
        used = set()
        for w in wanted:
            hit = _match_picture(w, have)
            if hit:
                used.add(hit)
            elif not _has_shared(w):
                issues.append({"severity": "ERROR", "code": "PICTURE_MISSING", "line": None, "slide": None,
                               "message": f"The script names the picture {w} but none was added with that name.",
                               "hint": "Add pictures and pick that file."})
        for h in have:
            if h not in used:
                issues.append({"severity": "WARN", "code": "PICTURE_UNUSED", "line": None, "slide": None,
                               "message": f"The picture {h} is not named in the script.", "hint": "Name it with an image: line or remove it."})
    return {
        "pictures": wanted,
        "ok": bool(spec.ok) and not any(i["code"] == "PICTURE_MISSING" for i in issues),
        "errors": sum(1 for i in issues if i["severity"] == "ERROR"),
        "warnings": sum(1 for i in issues if i["severity"] != "ERROR"),
        "issues": issues,
        "slides": slides,
        "caption": spec.caption or "",
        "hashtags": list(spec.hashtags or []),
        "title": str(meta.get("title") or (slides[0]["title"] if slides else "")).strip(),
        "style": str(meta.get("style") or ""),
        "format": str(meta.get("format") or ""),
    }


# --- Making a post ---

class Busy(Exception):
    pass


def save_pictures(post_id: str, script: str, files: List[tuple], replace: bool = False) -> List[str]:
    """Save uploaded pictures for a post under the exact spelling the script uses (extension kept from the
    upload when the script leaves it off). files = [(upload name, bytes)]. Returns the saved names.
    A post keeps only as many pictures as its script names: a picture the script doesn't name, or one too many,
    is refused, and a new upload of a picture the post already has takes its place."""
    from PIL import Image
    if len(files) > MAX_PICTURES:
        raise ValueError(f"At most {MAX_PICTURES} pictures at a time.")
    wanted = picture_names(script)
    folder = PICTURES_DIR / post_id
    staged: List[tuple] = []
    for upload, data in files:
        base = Path(upload or "").name
        if not base:
            continue
        ext = Path(base).suffix.lower()
        if ext not in PICTURE_EXTS:
            raise ValueError(f"{base}: only JPG, PNG or WEBP pictures.")
        if len(data) > MAX_PICTURE_BYTES:
            raise ValueError(f"{base} is larger than 15 MB.")
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception:
            raise ValueError(f"{base} is not a readable picture.") from None
        hit = _match_picture(base, wanted)
        if not hit:
            raise ValueError(f"{base}: the script doesn't name that picture. "
                             + (f"It names: {', '.join(wanted)}." if wanted else "It has no image: lines yet."))
        staged.append((hit if Path(hit).suffix.lower() in PICTURE_EXTS else hit + ext, data))
    if not staged:
        return []
    final = {Path(n).stem.lower() for n in ([] if replace else uploaded_names(post_id))}
    final |= {Path(n).stem.lower() for n, _ in staged}
    if len(final) > len(wanted):
        raise ValueError(f"The script names {len(wanted)} picture{'s' if len(wanted) != 1 else ''} "
                         f"({', '.join(wanted)}); that would make {len(final)}. Remove one first.")
    if replace:
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in staged:
        for old in list(folder.iterdir()):          # same picture, another extension: the new one takes its place
            if old.is_file() and old.name != name and Path(old.name).stem.lower() == Path(name).stem.lower():
                old.unlink()
        (folder / name).write_bytes(data)
    return [n for n, _ in staged]


def remove_picture(post_id: str, name: str) -> bool:
    """Delete one uploaded picture of a post (exact file name). True when it was there."""
    base = Path(name or "").name
    path = PICTURES_DIR / post_id / base
    if base and path.is_file():
        path.unlink()
        return True
    return False


def _has_shared(name: str) -> bool:
    """True when the name is a picture already in the engine's shared images folder (a stock pick)."""
    d = ENGINE_DIR / "images"
    return d.is_dir() and _match_picture(name, [p.name for p in d.iterdir() if p.is_file()]) is not None


def _default_style(project_id: str) -> str:
    """Commercial content projects draw in the studio style; everything else keeps grid_pill."""
    project = _find_record("projects", project_id) if (project_id and _find_record) else None
    return "studio" if project and project.get("contentKind") == "commercial" else "grid_pill"


def brand_kit(project: Optional[dict]) -> Optional[dict]:
    """The project's brand kit for the engine's --brand file, with the stored logo's absolute path. None when it has none."""
    brand = (project or {}).get("brand")
    if not isinstance(brand, dict) or not brand:
        return None
    kit = {k: brand[k] for k in ("name", "bg", "ink", "accent", "soft", "fontPair", "footer", "whatsapp", "handle", "logoBackground") if brand.get(k)}
    kit.setdefault("name", (project or {}).get("name") or "")
    pid = str((project or {}).get("id") or "")
    d = BRAND_LOGOS_DIR / pid if re.match(r"^[A-Za-z0-9_-]{1,64}$", pid) else None
    if d is not None and d.is_dir():      # the newest uploaded logo (a cancelled edit may leave the record one version behind)
        files = sorted(d.glob("logo-*"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
        if files:
            kit["logo"] = str(files[-1])
    return kit


def _clean_script(script: str) -> str:
    return (script or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")


def start(script: str, title: str = "", style: str = "", fmt: str = "", project_id: str = "", scheduled_for: str = "",
          pictures: Optional[List[tuple]] = None) -> dict:
    """Save a script and draw it now, or (with scheduled_for) keep it "planned" until content_schedule draws it ahead of that time."""
    script = _clean_script(script)
    if not script.strip():
        raise ValueError("Paste a script first.")
    if len(script) > MAX_SCRIPT:
        raise ValueError(f"That script is {len(script):,} characters; the limit is {MAX_SCRIPT:,}.")
    if style and style not in STYLES:
        raise ValueError(f"Style must be one of {', '.join(STYLES)}.")
    if fmt and fmt not in FORMATS:
        raise ValueError(f"Size must be one of {', '.join(FORMATS)}.")
    post_id = uuid.uuid4().hex[:12]
    if pictures:
        try:
            save_pictures(post_id, script, pictures)
        except ValueError:
            shutil.rmtree(PICTURES_DIR / post_id, ignore_errors=True)
            raise
    report = check(script, uploaded_names(post_id) if pictures else None)
    if not report["ok"]:
        shutil.rmtree(PICTURES_DIR / post_id, ignore_errors=True)
        first = next((i for i in report["issues"] if i["severity"] == "ERROR"), None)
        where = f" (line {first['line']})" if first and first.get("line") else ""
        raise ValueError(f"The script has {report['errors']} error(s); fix them first. {first['message'] if first else ''}{where}".strip())
    planned_for = parse_schedule(scheduled_for) if scheduled_for else None
    if not planned_for and queue_length() >= MAX_QUEUE:
        shutil.rmtree(PICTURES_DIR / post_id, ignore_errors=True)
        raise Busy(f"{MAX_QUEUE} posts are already waiting. Try again in a minute.")
    post = {
        "id": post_id,
        "pictures": [],         # shared-folder pictures (stock or downloaded) the engine used; deleted when posted
        "createdAt": _utc(),
        "title": (title or report["title"] or "Untitled post").strip()[:120],
        "script": script,
        "style": style or report["style"] or _default_style(project_id),
        "format": fmt or report["format"] or "portrait",
        "projectId": project_id or None,
        "taskId": None,
        "scheduledFor": planned_for,   # ISO time (UTC) the post goes live; set from the project Pipeline
        "remindStage": 0,       # post-time reminders sent so far: 0 none, 1 at the time, 2 next morning (content_schedule.py)
        "wontPost": False,      # dropped: no reminders, shown as Dropped, files kept
        "status": "planned" if planned_for else "queued",
        "error": "",
        "log": [],
        "progress": {"done": 0, "total": len(report["slides"])},
        "slideCount": 0,
        "slides": [],
        "caption": report["caption"],
        "hashtags": report["hashtags"],
        "audit": None,
        "auditNote": "",
        "seconds": None,
        "finishedAt": None,
        "review": "approved" if planned_for else "pending",   # a date means you intend to post it
        "archived": False,     # a rejected post is archived: the script is kept, the slides removed
        "archivedAt": None,
        "posted": False,
        "postedAt": None,
        "emailed": False,
        "emailError": "",
    }
    save(post)
    if not planned_for:
        _spawn(_run(post))
    return post


def planned() -> List[dict]:
    """Posts saved with a date, waiting for their turn to be drawn."""
    conn = _db()
    try:
        rows = conn.execute("SELECT payload FROM posts WHERE status = 'planned'").fetchall()
    finally:
        conn.close()
    return [json.loads(r["payload"]) for r in rows]


def release(post: dict) -> bool:
    """Start drawing a planned post. Must run on the event loop. False when it is not planned or the queue is full."""
    if post.get("status") != "planned" or queue_length() >= MAX_QUEUE:
        return False
    post["status"] = "queued"
    _note(post, "Drawing ahead of its time")
    save(post)
    _spawn(_run(post))
    return True


def restart(post: dict, script: str = "", style: str = "", fmt: str = "") -> dict:
    """Draw the same post again, optionally with an edited script."""
    if post["status"] in ("queued", "running"):
        raise ValueError("This post is still being made.")
    if script:
        script = _clean_script(script)
        if len(script) > MAX_SCRIPT:
            raise ValueError(f"That script is {len(script):,} characters; the limit is {MAX_SCRIPT:,}.")
        report = check(script, uploaded_names(post["id"]) if (PICTURES_DIR / post["id"]).is_dir() else None)
        if not report["ok"]:
            raise ValueError(f"The script has {report['errors']} error(s); fix them first.")
        post["script"] = script
        post["caption"], post["hashtags"] = report["caption"], report["hashtags"]
        post["progress"] = {"done": 0, "total": len(report["slides"])}
    if style in STYLES:
        post["style"] = style
    if fmt in FORMATS:
        post["format"] = fmt
    if queue_length() >= MAX_QUEUE:
        raise Busy(f"{MAX_QUEUE} posts are already waiting. Try again in a minute.")
    post.update(status="queued", error="", log=[], audit=None, auditNote="", seconds=None, finishedAt=None,
                emailed=False, emailError="", posted=False, postedAt=None)
    post["progress"]["done"] = 0
    _hot.invalidate(post["id"])  # the slides are about to be redrawn
    save(post)
    _spawn(_run(post))
    return post


def _spawn(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# Free picture sources. Wikimedia Commons needs no key; the others use a free key saved from Settings
# (kept in sage_secrets.json beside the database, handed to the slide engine's environment).
PICTURE_KEYS = {"unsplash": "UNSPLASH_ACCESS_KEY", "pexels": "PEXELS_API_KEY", "pixabay": "PIXABAY_API_KEY"}


def picture_keys() -> Dict[str, str]:
    secrets = notifier._secrets()
    return {name: str(secrets.get(env) or os.getenv(env, "")).strip() for name, env in PICTURE_KEYS.items()}


def picture_sources() -> dict:
    """Which picture sources are on, never the keys themselves."""
    keys = picture_keys()
    out = {name: {"set": bool(k), "last4": k[-4:] if len(k) >= 8 else ""} for name, k in keys.items()}
    out["wikimedia"] = {"set": True, "last4": ""}
    return out


def save_picture_key(name: str, value: str) -> None:
    env = PICTURE_KEYS[name]
    secrets = notifier._secrets()
    value = "".join(value.split())
    if value:
        secrets[env] = value
    else:
        secrets.pop(env, None)
    notifier.SECRETS_FILE.touch(mode=0o600, exist_ok=True)
    notifier.SECRETS_FILE.write_text(json.dumps(secrets))


def _engine_env() -> Dict[str, str]:
    env = dict(os.environ)
    for name, key in picture_keys().items():
        if key:
            env[PICTURE_KEYS[name]] = key
    env["PYTHONPATH"] = str(ENGINE_DIR / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # The Sage service has no user namespaces to spare for Chromium's sandbox.
    env.setdefault("AUTOCONTENT_NO_SANDBOX", "1")
    if not env.get("AUTOCONTENT_CHROMIUM") and not _playwright_browser_present():
        system = shutil.which("chromium") or shutil.which("chromium-browser")
        if system:
            env["AUTOCONTENT_CHROMIUM"] = system
    env.pop("GROQ_API_KEY", None)  # script mode never calls an AI
    return env


def _note(post: dict, text: str) -> None:
    post["log"].append({"at": _utc(), "text": text[:300]})
    del post["log"][:-LOG_LINES]


async def _run(post: dict) -> None:
    async with _lock:  # one post at a time on the Pi
        folder = POSTS_DIR / post["id"]
        shutil.rmtree(folder, ignore_errors=True)
        (folder / "out").mkdir(parents=True, exist_ok=True)
        script_file = folder / "script.md"
        script_file.write_text(post["script"], encoding="utf-8")
        up = PICTURES_DIR / post["id"]
        if up.is_dir():   # the draw folder was just wiped: bring the uploaded pictures back in
            (folder / "images").mkdir(parents=True, exist_ok=True)
            for f in up.iterdir():
                if f.is_file():
                    shutil.copy2(f, folder / "images" / f.name)
        post["pictures"] = []
        post["status"] = "running"
        post["slides"], post["slideCount"] = [], 0
        _note(post, "Started")
        await save_async(post)
        await _announce(post)
        await _ensure_task(post)
        code = None
        try:
            code = await _draw(post, folder, script_file)
        except asyncio.TimeoutError:
            post["status"], post["error"] = "failed", f"Drawing took longer than {RENDER_TIMEOUT // 60} minutes and was stopped."
        except Exception as e:
            post["status"], post["error"] = "failed", str(e)[:300] or e.__class__.__name__
        _finish(post, folder, code)
        if post["status"] == "done":
            # Make every file the app and the email use (thumbnails, previews,
            # full JPEGs, the ZIP) BEFORE saying "done", so opening a finished
            # post only ever reads files that already exist: nothing is encoded
            # while someone waits, and nothing races the copies being made.
            post["status"] = "running"
            _note(post, "Getting the images ready")
            await save_async(post)
            await _copies_in_child(post)
            post["status"] = "done"
        post["finishedAt"] = _utc()
        await save_async(post)
        await _announce(post)
        if post["status"] == "done":
            await _after_done(post)
        else:
            logstore.warn("posts", f"Post {post['id']} failed: {post['error']}")


# Drawing a post runs Chromium, which can take every core of the Pi for a
# minute or more. At normal priority the web server waited behind it, so Sage
# opened slowly or stalled on its splash while a post was being made. The
# engine and the Chromium it starts run at a low CPU priority (nice 15),
# so the app always gets served first; the post just takes a little longer.
ENGINE_NICE = int(os.environ.get("SAGE_POSTS_NICE", "15"))


def _lower_priority() -> None:
    """In the child before it starts: low CPU priority, and low disk priority
    too (see lowprio.py), since on a Pi with a slow disk the engine's files are
    what stall the web app, more than its CPU."""
    lowprio.lower(ENGINE_NICE)


# The engine and its Chromium are watched while they draw. Above this much
# memory (in MB, for the engine and everything it started) they are stopped
# with a plain message, so one huge post can't push the Pi into swapping or
# take the web app down with it. 0 turns the limit off.
def _max_engine_mb() -> int:
    try:
        return max(0, int(float(os.environ.get("SAGE_POSTS_MAX_MB", "2000"))))
    except ValueError:
        return 2000


MEMORY_CHECK_SECONDS = 2.0
COPIES_TIMEOUT = 300  # seconds for one post's JPEG copies


async def _draw(post: dict, folder: Path, script_file: Path) -> int:
    argv = [sys.executable, "-m", "autocontent", "run", str(script_file), "--spec",
            "-o", str(folder / "out"), "--style", post["style"], "--format", post["format"]]
    project = _project(post)
    if project and project.get("contentKind") == "commercial":
        # a shop post is always studio, with the shop's kit, whatever the script header says
        post["style"] = "studio"
        argv[argv.index("--style") + 1] = "studio"
        argv.append("--force-style")
    if post.get("style") == "studio" or re.search(r"(?im)^\s*style\s*:\s*studio\b", post.get("script") or ""):
        kit = brand_kit(project) or {"name": (project or {}).get("name") or ""}
        if kit:
            brand_file = folder / "brand.json"
            brand_file.write_text(json.dumps(kit, ensure_ascii=False), encoding="utf-8")
            argv += ["--brand", str(brand_file)]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(ENGINE_DIR), env=_engine_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        preexec_fn=_lower_priority if os.name == "posix" else None,
        start_new_session=True,  # its own process group, so we can stop Chromium with it
    )
    errors: List[str] = []
    last_save = [0.0]

    async def read() -> None:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            m = PROGRESS.match(line)
            text = m.group(3) if m else line
            used = PICTURE_USED.search(text)
            if used:
                name = Path(used.group(1).strip()).name
                if name not in post.setdefault("pictures", []):
                    post["pictures"].append(name)
                continue
            if not m and not re.search(r"error|fail|warn|AUDIT|problem|not found|Traceback", line, re.I):
                continue  # keep the log to the engine's progress lines and anything alarming
            errors.append(text)
            del errors[:-12]
            step = SLIDE_STEP.search(text)
            if step:
                post["progress"] = {"done": int(step.group(1)) - 1, "total": int(step.group(2))}
            _note(post, text)
            # Save on each new slide, or at most once a second: the engine prints
            # many lines, and each save is a database write.
            now = time.monotonic()
            if step or now - last_save[0] >= 1.0:
                last_save[0] = now
                await save_async(post)
                await _announce(post)

    limit_mb = _max_engine_mb()
    peak = [0.0]
    over = [0.0]

    async def watch() -> None:
        while proc.returncode is None:
            await asyncio.sleep(MEMORY_CHECK_SECONDS)
            used = await asyncio.to_thread(lowprio.group_rss_mb, proc.pid)
            if used is None:
                return  # no /proc here: nothing to watch
            peak[0] = max(peak[0], used)
            if limit_mb and used > limit_mb:
                over[0] = used
                lowprio.kill_group(proc.pid)
                return

    started = datetime.datetime.now()
    watcher = asyncio.create_task(watch())
    try:
        await asyncio.wait_for(asyncio.gather(read(), proc.wait()), timeout=RENDER_TIMEOUT)
    except asyncio.TimeoutError:
        lowprio.kill_group(proc.pid)  # Chromium too, not just the engine
        proc.kill()
        raise
    finally:
        watcher.cancel()
    post["seconds"] = round((datetime.datetime.now() - started).total_seconds(), 1)
    if peak[0]:
        post["peakMb"] = round(peak[0])
    if over[0]:
        raise RuntimeError(f"Drawing used more than {limit_mb} MB of memory (it reached {round(over[0])} MB) and was stopped. "
                           "Try a shorter script, or raise SAGE_POSTS_MAX_MB.")
    if proc.returncode not in (0, 2):
        post["error"] = _plain_error(errors)
    return proc.returncode or 0


def _plain_error(lines: List[str]) -> str:
    useful = [l for l in lines if not l.startswith("Rendering")]
    if any("Executable doesn't exist" in l or "playwright install" in l for l in lines):
        return "Chromium isn't installed on the Pi. Run: playwright install chromium"
    return (useful[-1] if useful else "The slide maker stopped without saying why.")[:300]


def _finish(post: dict, folder: Path, code: Optional[int]) -> None:
    out = folder / "out"
    pngs = sorted(out.glob("slide_*.png"))
    post["slides"] = [p.name for p in pngs]
    post["slideCount"] = len(pngs)
    if post["status"] == "failed":
        return
    if code in (0, 2) and pngs:
        post["status"] = "done"
        post["progress"] = {"done": len(pngs), "total": len(pngs)}
        post["audit"] = "fail" if code == 2 else "pass"
        audit = out / "audit.md"
        post["auditNote"] = _audit_note(audit) if code == 2 and audit.exists() else ""
        caption = out / "caption.txt"
        if caption.exists():
            post["caption"] = caption.read_text(encoding="utf-8", errors="replace").strip()
    else:
        post["status"] = "failed"
        post["error"] = post["error"] or "No slides came out."


def _audit_note(path: Path) -> str:
    """The first few lines of audit.md that say what is wrong."""
    lines = [l.strip(" -*#") for l in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    bad = [l for l in lines if re.search(r"fail|error|too long|missing|overflow", l, re.I)]
    return " | ".join(bad[:3])[:400]


# --- Linking to the project's task ---

def _project(post: dict) -> Optional[dict]:
    if not post.get("projectId") or not _find_record:
        return None
    return _find_record("projects", post["projectId"])


def _stage_fields(post: dict, stage: str, status: str) -> dict:
    project = _project(post)
    if project and str(project.get("type") or "") == "content" and stage in item_shape.TYPE_STAGES["content"]:
        return {"status": status, "stage": stage, **_when_fields(post)}
    return {"status": status, **_when_fields(post)}


async def _ensure_task(post: dict) -> None:
    """A post in a project is a task there: Script while drawing, Ready when done."""
    if post.get("review") != "approved" or not post.get("projectId") or not _create_record or not _project(post) or post.get("taskId"):
        return   # a post is a task only once you approve it (or schedule it, which approves it)
    try:
        item = await _create_record("workItems", {
            "title": f"Post: {post['title']}", "projectId": post["projectId"], "entityType": "task",
            "labels": ["post"], "postId": post["id"],
            "description": "Made with Auto Content. Open the post from Sage > Posts.",
            **_stage_fields(post, *_task_stage(post)),
        })
        post["taskId"] = item.get("id")
        await save_async(post)
    except Exception as e:
        logstore.warn("posts", f"Couldn't add the task for post {post['id']}: {e}")


async def _move_task(post: dict, stage: str, status: str) -> None:
    if not post.get("taskId") or not _update_record:
        return
    try:
        await _update_record("workItems", post["taskId"], _stage_fields(post, stage, status))
    except Exception as e:
        logstore.warn("posts", f"Couldn't move the task for post {post['id']}: {e}")


def _task_stage(item: dict) -> tuple:
    """(stage, status) the item's task should show for where the item stands."""
    if item.get("wontPost"):
        return "incomplete", "done"
    if item.get("posted"):
        return "published", "done"
    if item.get("status") == "done":
        return "editing", "in_progress"
    if item.get("status") == "waiting":
        return "recording", "in_progress"   # a reel that needs your own voice
    return "scripting", "in_progress"


def _when_fields(item: dict) -> dict:
    """The task's date and time follow the slot the piece is scheduled for (in the app's time zone),
    so the project's board, Calendar and Today show it. A piece with no slot clears them."""
    at = item.get("scheduledFor")
    if not at:
        return {"dueDate": None, "dueTime": None}
    try:
        tz = notifier._tz(notifier.get_prefs())
        local = datetime.datetime.fromisoformat(str(at).replace("Z", "+00:00")).astimezone(tz)
    except Exception:
        return {}
    return {"dueDate": local.strftime("%Y-%m-%d"), "dueTime": local.strftime("%H:%M")}


async def relink_project(item: dict, project_id: str, kind: str, save) -> dict:
    """Put a post or reel in a project, or move it to another one, at any time. Its task comes
    along (or is made), so the project's Pipeline, Week and counts pick it up. kind is "Post" or "Reel"."""
    if not project_id or not _find_record or not _create_record or not _update_record:
        raise ValueError("Pick a project.")
    project = _find_record("projects", project_id)
    if not project:
        raise ValueError("That project doesn't exist.")
    item["projectId"] = project_id
    fields = _stage_fields(item, *_task_stage(item))
    task = None
    if item.get("review") != "approved" and not item.get("taskId"):
        await save(item)   # not approved yet: it joins the project but isn't a task
        return item
    if item.get("taskId"):
        try:
            task = await _update_record("workItems", item["taskId"], {"projectId": project_id, "areaId": None, "isInbox": False, **fields})
        except Exception:
            task = None   # the old task was deleted: make a new one below
    if task is None:
        id_key = "postId" if kind == "Post" else "reelId"
        task = await _create_record("workItems", {
            "title": f"{kind}: {item['title']}", "projectId": project_id, "entityType": "task",
            "labels": [kind.lower()], id_key: item["id"],
            "description": f"Made with Auto Content. Open the {kind.lower()} from Sage > {kind}s.",
            **fields,
        })
        item["taskId"] = task.get("id")
    await save(item)
    return item


# Set by db_server (speaker.py): Herald says a scheduled post or reel is ready.
on_content_ready: Optional[Callable[[dict], Awaitable[None]]] = None


def ready_facts(item: dict, kind: str) -> dict:
    """What Herald is told about a finished post or reel that has a date."""
    tz = notifier._tz(notifier.get_prefs())
    facts = {"kind": kind, "title": item.get("title", ""), "when": "", "late": False,
             "project": (_project(item) or {}).get("name", "")}
    try:
        due = datetime.datetime.fromisoformat(str(item.get("scheduledFor")).replace("Z", "+00:00")).astimezone(tz)
        clock = due.strftime("%I:%M %p").lstrip("0").replace(":00", "")
        facts["when"] = f"{due.strftime('%A')} at {clock}"
        facts["late"] = due < datetime.datetime.now(tz)
    except (TypeError, ValueError):
        pass
    return facts


# Set by db_server (speaker.py): Herald says it is time to post something that is ready.
on_post_due: Optional[Callable[[dict], Awaitable[None]]] = None


async def _say_due(item: dict, kind: str, stage: int) -> None:
    if on_post_due is None:
        return
    try:
        await on_post_due({**ready_facts(item, kind), "stillWaiting": stage > 1})
    except Exception as e:
        logstore.warn("posts", f"Herald couldn't announce the post time for {kind} {item.get('id')}: {e}")


async def _say_ready(item: dict, kind: str) -> None:
    if not item.get("scheduledFor") or on_content_ready is None:
        return
    try:
        await on_content_ready(ready_facts(item, kind))
    except Exception as e:
        logstore.warn("posts", f"Herald couldn't announce {kind} {item.get('id')}: {e}")


async def _after_done(post: dict) -> None:
    await _move_task(post, "editing", "in_progress")
    await _email(post)
    await _say_ready(post, "post")


# --- Email ---

def post_link(post: dict) -> str:
    return notifier._view_link(f"post={post['id']}")


def thumbnails(post: dict, limit: int = EMAIL_THUMBS) -> List[bytes]:
    from PIL import Image
    out = []
    for name in post["slides"][:limit]:
        path = POSTS_DIR / post["id"] / "out" / name
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 2))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=78, optimize=True)
                out.append(buf.getvalue())
        except OSError:
            continue
    return out


def build_email(post: dict, thumbs: List[bytes], *, to_phone: bool = False):
    link = post_link(post)
    count = post["slideCount"]
    failed_audit = post.get("audit") == "fail"
    heading = f"Your post is ready: {post['title']}" if not failed_audit else f"Your post is ready, but check it: {post['title']}"
    intro = f"{count} slides" + (f" in {post['seconds']:.0f} seconds" if post.get("seconds") else "") + ". "
    intro += "Open it on your phone and tap Share to send the slides to Instagram." if link else "Open Sage > Posts to share it."
    if failed_audit and post.get("auditNote"):
        intro += f" The audit flagged: {post['auditNote']}"
    cids = [f"slide{n + 1}" for n in range(len(thumbs))]
    strip = "".join(
        f'<a href="{link or "#"}"><img src="cid:{cid}" alt="Slide {n + 1}" width="{THUMB_WIDTH // 2}" '
        f'style="width:48%;max-width:{THUMB_WIDTH // 2}px;border-radius:8px;margin:0 1% 8px 0;border:1px solid #e6e6ec"></a>'
        for n, cid in enumerate(cids)
    )
    more = f'<p style="color:#888;font-size:13px;margin:0 0 8px">+ {count - len(thumbs)} more in Sage</p>' if count > len(thumbs) else ""
    caption = post.get("caption") or ""
    caption_html = (
        '<h2 style="font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#888;margin:22px 0 6px">Caption (press and hold to copy)</h2>'
        f'<div style="font-size:15px;line-height:1.5;white-space:pre-wrap;background:#f4f4f7;border-radius:10px;padding:12px">{_esc(caption)}</div>'
        if caption else ""
    )
    extra = f'<div style="margin-top:14px">{strip}{more}</div>{caption_html}'
    cta = "Share to Instagram" if link else "Open Sage"
    html_body = notifier.email_html(heading, intro, [], link, cta=cta, preheader=intro, extra_html=extra)
    text = notifier.email_text(heading, intro, [], link, cta=cta)
    if caption:
        text += "\n\nCAPTION\n" + caption
    return heading, text, html_body, dict(zip(cids, thumbs))


def _esc(value: str) -> str:
    import html
    return html.escape(value)


async def _email(post: dict, *, force: bool = False) -> bool:
    prefs = await asyncio.to_thread(notifier.get_prefs)
    if not force and not prefs["email"].get("postReady", True):
        return False
    if not notifier.email_ready(prefs):
        post["emailError"] = "Email isn't set up yet (Settings > Notifications)."
        await save_async(post)
        return False
    try:
        thumbs = await asyncio.to_thread(thumbnails, post)
        heading, text, html_body, images = build_email(post, thumbs)
        await asyncio.to_thread(notifier.send_email, prefs, heading, text, html_body, images)
        post["emailed"], post["emailError"] = True, ""
        logstore.info("posts", f"Emailed post {post['id']} ({post['slideCount']} slides)")
    except Exception as e:
        post["emailed"], post["emailError"] = False, str(e)[:200] or e.__class__.__name__
        logstore.warn("posts", f"Email for post {post['id']} failed: {post['emailError']}")
    await save_async(post)
    await _announce(post)
    return post["emailed"]


# --- Files ---

def slide_path(post: dict, n: int) -> Optional[Path]:
    if 1 <= n <= len(post["slides"]):
        path = POSTS_DIR / post["id"] / "out" / post["slides"][n - 1]
        return path if path.is_file() else None
    return None


def zip_bytes(post: dict) -> bytes:
    out = POSTS_DIR / post["id"] / "out"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:  # PNGs don't compress
        for name in post["slides"]:
            if (out / name).is_file():
                z.write(out / name, name)
        z.writestr("caption.txt", post.get("caption") or "")
        z.writestr("script.md", post.get("script") or "")
        if (out / "audit.md").is_file():
            z.write(out / "audit.md", "audit.md")
    return buf.getvalue()


def qr_svg(url: str) -> str:
    import segno
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2, dark="#17171a", light="#ffffff", xmldecl=False)
    return buf.getvalue().decode("utf-8")


def _other_posts(post_id: str) -> List[dict]:
    conn = _db()
    try:
        return [json.loads(r[0]) for r in conn.execute("SELECT payload FROM posts WHERE id != ?", (post_id,))]
    finally:
        conn.close()


def delete(post_id: str) -> bool:
    conn = _db()
    try:
        cur = conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        conn.commit()
    finally:
        conn.close()
    _hot.invalidate(post_id)
    shutil.rmtree(POSTS_DIR / post_id, ignore_errors=True)
    shutil.rmtree(PICTURES_DIR / post_id, ignore_errors=True)
    return cur.rowcount > 0


def _strip_media(post: dict) -> None:
    """Remove a post's rendered slides (and their copies/ZIP), keeping its script so it can be
    redrawn from the archive later."""
    _hot.invalidate(post["id"])
    shutil.rmtree(POSTS_DIR / post["id"] / "out", ignore_errors=True)
    post["slides"] = []
    post["slideCount"] = 0


# --- Routes ---

router = APIRouter()


class CheckBody(BaseModel):
    script: str
    pictures: Optional[List[str]] = None   # file names chosen but not uploaded yet
    postId: str = ""                       # an existing post: use its uploaded pictures


class NewPost(BaseModel):
    script: str
    title: str = ""
    style: str = ""
    format: str = ""
    projectId: str = ""
    scheduledFor: str = ""   # ISO time: keep the script and draw it ahead of this time


class Again(BaseModel):
    script: str = ""
    style: str = ""
    format: str = ""


def _missing() -> JSONResponse:
    return JSONResponse({"success": False, "error": "No such post"}, status_code=404)


def _bad(message: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"success": False, "error": message}, status_code=code)


@router.get("/api/posts")
def posts_list(projectId: str = "", limit: int = 60, archived: bool = False):
    return {"success": True, "status": status(),
            "posts": recent(projectId, max(1, min(limit, 100)), archived)}


@router.get("/api/posts/status")
def posts_status():
    return {"success": True, "status": status()}


class PictureKeys(BaseModel):
    unsplash: Optional[str] = None
    pexels: Optional[str] = None
    pixabay: Optional[str] = None


@router.get("/api/posts/pictures")
def posts_pictures():
    return {"success": True, "sources": picture_sources()}


@router.put("/api/posts/pictures")
def posts_pictures_save(body: PictureKeys):
    """A key is replaced when sent, removed when sent empty, and left alone when left out."""
    for name in PICTURE_KEYS:
        value = getattr(body, name)
        if value is not None:
            if len(value) > 200:
                return _bad("That key is too long to be right.")
            save_picture_key(name, value)
    return {"success": True, "sources": picture_sources()}


@router.post("/api/posts/check")
def posts_check(body: CheckBody):
    if len(body.script) > MAX_SCRIPT:
        return _bad(f"That script is {len(body.script):,} characters; the limit is {MAX_SCRIPT:,}.")
    try:
        names = body.pictures if body.pictures is not None else (uploaded_names(body.postId) if body.postId else None)
        return {"success": True, "check": check(_clean_script(body.script), names)}
    except Exception as e:
        return _bad(f"Couldn't read that script: {str(e)[:200]}")


@router.post("/api/posts")
async def posts_create(body: NewPost):
    if not status()["ready"]:
        return _bad("The slide maker isn't ready on this Pi. " + " ".join(status()["problems"]), 503)
    try:
        post = start(body.script, body.title, body.style, body.format, body.projectId, body.scheduledFor)
    except ValueError as e:
        return _bad(str(e))
    except Busy as e:
        return _bad(str(e), 429)
    return {"success": True, "post": with_media(post)}


@router.post("/api/posts/with-pictures")
async def posts_create_with_pictures(request: Request):
    """Same as POST /api/posts, but multipart: fields script, title, style, format, projectId, scheduledFor and files `pictures`."""
    if not status()["ready"]:
        return _bad("The slide maker isn't ready on this Pi. " + " ".join(status()["problems"]), 503)
    form = await request.form()
    files = []
    for f in form.getlist("pictures"):
        if hasattr(f, "read"):
            files.append((getattr(f, "filename", "") or "", await f.read()))
    g = lambda k: str(form.get(k) or "")
    try:
        post = start(g("script"), g("title"), g("style"), g("format"), g("projectId"), g("scheduledFor"), pictures=files)
    except ValueError as e:
        return _bad(str(e))
    except Busy as e:
        return _bad(str(e), 429)
    return {"success": True, "post": with_media(post)}


@router.get("/api/posts/{post_id}/pictures")
def posts_pictures_list(post_id: str):
    if not get(post_id):
        return _missing()
    return {"success": True, "pictures": uploaded_names(post_id)}


@router.post("/api/posts/{post_id}/pictures")
async def posts_pictures_add(post_id: str, request: Request):
    """Add pictures (multipart files `pictures`) without touching the others; one that the post already has is replaced.
    Refused when the script names fewer pictures than that would make."""
    post = get(post_id)
    if not post:
        return _missing()
    form = await request.form()
    files = []
    for f in form.getlist("pictures"):
        if hasattr(f, "read"):
            files.append((getattr(f, "filename", "") or "", await f.read()))
    try:
        save_pictures(post_id, post["script"], files)
    except ValueError as e:
        return _bad(str(e))
    return {"success": True, "pictures": uploaded_names(post_id)}


@router.delete("/api/posts/{post_id}/pictures/{name}")
def posts_pictures_remove(post_id: str, name: str):
    """Remove one uploaded picture; redraw the post after adding the right one."""
    if not get(post_id):
        return _missing()
    if not remove_picture(post_id, name):
        return _bad("That picture isn't on this post.", 404)
    return {"success": True, "pictures": uploaded_names(post_id)}


@router.put("/api/posts/{post_id}/pictures")
async def posts_pictures_put(post_id: str, request: Request):
    """Replace a post's uploaded pictures (multipart files `pictures`); redraw it afterwards."""
    post = get(post_id)
    if not post:
        return _missing()
    form = await request.form()
    files = []
    for f in form.getlist("pictures"):
        if hasattr(f, "read"):
            files.append((getattr(f, "filename", "") or "", await f.read()))
    try:
        save_pictures(post_id, post["script"], files, replace=True)
    except ValueError as e:
        return _bad(str(e))
    return {"success": True, "pictures": uploaded_names(post_id)}


@router.get("/api/posts/format")
def posts_format(kind: str = ""):
    """The post script format guide (POST_FORMAT.md; SHOP_FORMAT.md with kind=shop), as a file to download."""
    name = "SHOP_FORMAT.md" if kind == "shop" else "POST_FORMAT.md"
    guide = ENGINE_DIR / name
    if not guide.is_file():
        return JSONResponse({"success": False, "error": "The format guide isn't on this Pi."}, status_code=404)
    return FileResponse(guide, media_type="text/markdown; charset=utf-8", filename=name)


@router.get("/api/posts/{post_id}")
def posts_get(post_id: str):
    post = get(post_id)
    return {"success": True, "post": with_media(post), "status": status()} if post else _missing()


@router.post("/api/posts/{post_id}/rerender")
async def posts_rerender(post_id: str, body: Again):
    post = get(post_id)
    if not post:
        return _missing()
    try:
        post = restart(post, body.script, body.style, body.format)
    except ValueError as e:
        return _bad(str(e), 409)
    except Busy as e:
        return _bad(str(e), 429)
    return {"success": True, "post": with_media(post)}


@router.post("/api/posts/{post_id}/posted")
async def posts_posted(post_id: str, undo: bool = False):
    post = get(post_id)
    if not post:
        return _missing()
    if post["status"] != "done":
        return _bad("Only a finished post can be marked as posted.", 409)
    post["posted"] = not undo
    post["postedAt"] = None if undo else _utc()
    if not undo:
        post["wontPost"] = False
    await save_async(post)
    if undo:
        instagram_link.clear("post", post)
        await save_async(post)
        await _move_task(post, "editing", "in_progress")
    else:
        await _move_task(post, "published", "done")
        await instagram_link.start("post", post, get, save_async)
        posted_cleanup.clean_post(post, POSTS_DIR / post["id"], _other_posts(post["id"]),
                                  ENGINE_DIR / "images", PICTURES_DIR / post["id"])
    return {"success": True, "post": with_media(post)}


@router.post("/api/posts/{post_id}/instagram")
async def posts_find_on_instagram(post_id: str):
    """Look for this post on Instagram now (the "Find on Instagram" button)."""
    post = get(post_id)
    if not post:
        return _missing()
    if not post.get("posted"):
        return _bad("Mark it as posted first.", 409)
    try:
        found = await instagram_link.try_once("post", post)
    except Exception as e:
        return _bad(f"Instagram would not answer: {e}", 502)
    if not found and post.get("instagramCheck") != "offline":
        post["instagramCheck"] = "missed"
    await save_async(post)
    return {"success": True, "found": found, "post": with_media(post)}


async def set_wont_post(item: dict, wont: bool, save) -> dict:
    """"Won't post": changed your mind. No more reminders, the date is cleared, the files are kept, and the
    task closes as Incomplete. wont=False brings it back to Ready."""
    item["wontPost"] = bool(wont)
    if wont:
        item["scheduledFor"] = None
        item["posted"], item["postedAt"] = False, None
    item["remindStage"] = 0
    await save(item)
    stage, status = _task_stage(item)
    if item.get("taskId") and _update_record:
        try:
            await _update_record("workItems", item["taskId"], _stage_fields(item, stage, status))
        except Exception as e:
            logstore.warn("posts", f"Couldn't move the task for {item.get('id')}: {e}")
    return item


class SkipBody(BaseModel):
    undo: bool = False


@router.post("/api/posts/{post_id}/skip")
async def posts_skip(post_id: str, body: SkipBody):
    post = get(post_id)
    if not post:
        return _missing()
    await set_wont_post(post, not body.undo, save_async)
    return {"success": True, "post": with_media(post)}


class ProjectBody(BaseModel):
    projectId: str = ""


@router.post("/api/posts/{post_id}/project")
async def posts_project(post_id: str, body: ProjectBody):
    post = get(post_id)
    if not post:
        return _missing()
    try:
        await relink_project(post, body.projectId, "Post", save_async)
    except ValueError as e:
        return _bad(str(e))
    return {"success": True, "post": with_media(post)}


class ScheduleBody(BaseModel):
    at: Optional[str] = None   # ISO datetime, or empty to unschedule


def parse_schedule(at: Optional[str]) -> Optional[str]:
    """An ISO datetime as UTC text, or None to clear. Raises ValueError for junk."""
    if not at:
        return None
    try:
        when = datetime.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("That date and time isn't valid.")
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.post("/api/posts/{post_id}/schedule")
async def posts_schedule(post_id: str, body: ScheduleBody):
    post = get(post_id)
    if not post:
        return _missing()
    try:
        post["scheduledFor"] = parse_schedule(body.at)
    except ValueError as e:
        return _bad(str(e))
    post["remindStage"] = 0   # a new time starts the reminders again
    if post["scheduledFor"] and post.get("review") != "rejected":
        post["review"] = "approved"   # scheduling is your approval: it shows on the calendar
    await save_async(post)
    await _ensure_task(post)
    await _move_task(post, *_task_stage(post))   # the task shows the new slot
    if post["status"] == "planned" and not post["scheduledFor"]:
        release(post)   # a planned post with no date is simply drawn now
    return {"success": True, "post": with_media(post)}


class ReviewBody(BaseModel):
    action: str = ""   # approve | reject | reset


@router.post("/api/posts/{post_id}/review")
async def posts_review(post_id: str, body: ReviewBody):
    """Approve a post (mark it ready to post), reject it (send it to the archive, keeping the
    script but removing the slides), or reset it back to pending."""
    post = get(post_id)
    if not post:
        return _missing()
    if post["status"] in ("queued", "running"):
        return _bad("Wait for it to finish, then approve or reject it.", 409)
    action = (body.action or "").strip().lower()
    if action == "approve":
        post.update(review="approved", archived=False, archivedAt=None)
        await save_async(post)
        await _ensure_task(post)
    elif action == "reject":
        post.update(review="rejected", archived=True, archivedAt=_utc(), posted=False, postedAt=None)
        _strip_media(post)
        await _move_task(post, "scripting", "todo")
    elif action == "reset":
        post.update(review="pending", archived=False, archivedAt=None)
    else:
        return _bad("Unknown review action.")
    await save_async(post)
    return {"success": True, "post": with_media(post)}


@router.post("/api/posts/{post_id}/restore")
async def posts_restore(post_id: str):
    """Bring a rejected post back from the archive and redraw its slides from the kept script."""
    post = get(post_id)
    if not post:
        return _missing()
    post.update(archived=False, archivedAt=None, review="pending")
    try:
        post = restart(post)
    except ValueError:
        await save_async(post)
    except Busy as e:
        await save_async(post)
        return _bad(str(e), 429)
    return {"success": True, "post": with_media(post)}


@router.post("/api/posts/{post_id}/send")
async def posts_send(post_id: str):
    """Email this post to the address in Settings (the "Send to my phone" button)."""
    post = get(post_id)
    if not post:
        return _missing()
    if post["status"] != "done":
        return _bad("This post isn't finished yet.", 409)
    sent = await _email(post, force=True)
    if not sent:
        return _bad(post.get("emailError") or "The email couldn't be sent.", 502)
    return {"success": True, "post": with_media(post)}


@router.delete("/api/posts/{post_id}")
def posts_delete(post_id: str):
    post = get(post_id)
    if not post:
        return _missing()
    if post["status"] in ("queued", "running"):
        return _bad("Wait for it to finish, then delete it.", 409)
    delete(post_id)
    return {"success": True}


@router.get("/api/posts/{post_id}/slides/{n}.png")
def posts_slide(post_id: str, n: int):
    post = get(post_id)
    path = slide_path(post, n) if post else None
    if not path:
        return _missing()
    return _serve_file(post, path, "png", n, "image/png")


PREVIEW_WIDTH = posts_copies.PREVIEW[0]


def _jpeg_copy(post: dict, n: int, kind: str, width: int, quality: int, subsampling: int) -> Optional[Path]:
    """A JPEG copy of slide n, made once and kept in out/<kind>/ (see posts_copies.py)."""
    src = slide_path(post, n)
    if not src:
        return None
    dest = POSTS_DIR / post["id"] / "out" / kind / f"{src.stem}.jpg"
    posts_copies.make_copy(src, dest, width, quality, subsampling)
    return dest


def share_jpeg(post: dict, n: int) -> Optional[Path]:
    """The slide as a JPEG for the phone's share sheet. Instagram lists itself
    for JPEG pictures, and several phones leave it out for large PNGs, so Share
    sends these. Made once, kept beside the PNGs, and the ZIP keeps the PNGs."""
    return _jpeg_copy(post, n, "share", *posts_copies.SHARE)


def thumb_jpeg(post: dict, n: int) -> Optional[Path]:
    """A tiny JPEG of the slide (240 px wide, a few KB) for the Posts list."""
    return _jpeg_copy(post, n, "thumb", *posts_copies.THUMB)


def preview_jpeg(post: dict, n: int) -> Optional[Path]:
    """A small JPEG of the slide (540 px wide, a few dozen KB) for the post
    page. The full PNGs are a few MB together, so showing those made the page
    sit on grey boxes over a slow link."""
    return _jpeg_copy(post, n, "preview", *posts_copies.PREVIEW)


async def _copies_in_child(post: dict) -> None:
    """Make the post's preview and share JPEGs in a small low-priority process
    instead of on threads inside the web server (encoding two dozen images
    competes with page requests for the CPU and the disk). If the child can't
    run, fall back to making them here."""
    out = POSTS_DIR / post["id"] / "out"
    script = Path(__file__).resolve().parent / "posts_copies.py"
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(script), str(out),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            preexec_fn=_lower_priority if os.name == "posix" else None,
            start_new_session=True,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=COPIES_TIMEOUT)
        except asyncio.TimeoutError:
            lowprio.kill_group(proc.pid)
            proc.kill()
            raise
        if proc.returncode != 0:
            raise RuntimeError((err or b"").decode("utf-8", errors="replace").strip()[-200:] or f"exit code {proc.returncode}")
    except Exception as e:
        logstore.warn("posts", f"Couldn't make the JPEG copies of post {post['id']} in a child process ({e or e.__class__.__name__}); making them here.")
        await asyncio.to_thread(prepare_copies, post)


def prepare_copies(post: dict) -> None:
    """Make every thumbnail, preview and share JPEG and the ZIP ahead of time,
    so the first visit to the post page doesn't wait for the Pi to encode them."""
    for n in range(1, len(post.get("slides") or []) + 1):
        try:
            thumb_jpeg(post, n)
            preview_jpeg(post, n)
            share_jpeg(post, n)
        except OSError as e:
            logstore.warn("posts", f"Couldn't make the JPEG copies of slide {n} of post {post['id']}: {e}")
    try:
        posts_copies.make_zip(POSTS_DIR / post["id"] / "out")
    except OSError as e:
        logstore.warn("posts", f"Couldn't make the ZIP of post {post['id']}: {e}")


@router.get("/api/posts/{post_id}/preview/{n}.jpg")
def posts_slide_preview(post_id: str, n: int):
    post = get(post_id)
    path = preview_jpeg(post, n) if post else None
    if not path:
        return _missing()
    return _serve_file(post, path, "preview", n, "image/jpeg")


@router.get("/api/posts/{post_id}/slides/{n}.jpg")
def posts_slide_jpeg(post_id: str, n: int):
    post = get(post_id)
    path = share_jpeg(post, n) if post else None
    if not path:
        return _missing()
    return _serve_file(post, path, "share", n, "image/jpeg")


@router.get("/api/posts/{post_id}/zip")
def posts_zip(post_id: str):
    post = get(post_id)
    if not post or not post["slides"]:
        return _missing()
    name = re.sub(r"[^A-Za-z0-9]+", "-", post["title"]).strip("-")[:40] or "post"
    path = _media_file(post_id, "zip", posts_copies.ZIP_NAME)
    if path:
        return FileResponse(path, media_type="application/zip", filename=f"{name}.zip")
    return Response(zip_bytes(post), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})


@router.get("/api/posts/{post_id}/qr.svg")
def posts_qr(post_id: str):
    post = get(post_id)
    link = post_link(post) if post else ""
    if not post or not link:
        return _missing()
    try:
        return Response(qr_svg(link), media_type="image/svg+xml")
    except ImportError:
        return _missing()


# --- Media files ---
#
# A finished post is a folder of plain files: the slide PNGs plus the JPEG
# copies and the ZIP that posts_copies.py makes once, when drawing ends. The
# app loads them the way a media server or Drop serves files: <img src> and
# <a href download> straight at /media/posts/..., so the browser does the
# work it is good at (parallel loads, lazy loading, progressive display,
# resuming, caching) and the Pi only hands over bytes:
#
#   * no database read, no JSON, no image encoding and no ZIP building per
#     request (old posts made before this get their missing copy made once);
#   * each URL carries ?v=<when it was drawn>, so it is cached for a year as
#     immutable: opening a post again costs no requests at all, and redrawing
#     a post changes v, so nothing stale is shown;
#   * ETag / Last-Modified (304s) and Range requests (resumable downloads),
#     from Starlette's FileResponse;
#   * ?download=<name> sends Content-Disposition: attachment.
#
# Still behind the sign-in: a request needs the login cookie or the API key,
# like the rest of Sage, or the post's own signed token (?t=), which the app
# only gets from an authenticated /api/posts call. The token lets an <img>
# work where the app talks to the Pi with the API key rather than a cookie.

MEDIA_PREFIX = "/media/posts/"
_MEDIA_DIRS = {"thumb": "thumb", "preview": "preview", "full": "share"}
_MEDIA_NAME = re.compile(r"slide_\d{2,3}\.(jpg|png)")
_media_auth: Optional[Callable[[Any], bool]] = None
_media_key: Optional[bytes] = None
_media_key_lock = threading.Lock()
MEDIA_CACHE = "private, max-age=31536000, immutable"


def set_media_auth(check: Callable[[Any], bool]) -> None:
    """db_server hands over its own check (login cookie or API key)."""
    global _media_auth
    _media_auth = check


def _key() -> bytes:
    """The secret that signs media tokens, made once and kept beside the data.
    Delete media.key to make every old media link stop working."""
    global _media_key
    with _media_key_lock:
        if _media_key is None:
            path = notifier.DATA_DIR / "media.key"
            try:
                key = path.read_bytes().strip()
            except OSError:
                key = b""
            if len(key) < 32:
                key = secrets.token_hex(32).encode()
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(key)
                    os.chmod(path, 0o600)
                except OSError:
                    pass  # links then last until the next restart
            _media_key = key
        return _media_key


def media_token(post_id: str) -> str:
    return hmac.new(_key(), f"post-media:{post_id}".encode(), hashlib.sha256).hexdigest()[:24]


def media_version(post: dict) -> str:
    return re.sub(r"[^0-9]", "", str(post.get("finishedAt") or "")) or "0"


def media_info(post: dict) -> Optional[dict]:
    """Where the app loads this post's files from; None until it is done."""
    if post.get("status") != "done" or not post.get("slideCount"):
        return None
    return {"base": f"{MEDIA_PREFIX}{post['id']}", "v": media_version(post), "t": media_token(post["id"])}


def with_media(post: dict) -> dict:
    out = {**post, "media": media_info(post)}
    out.setdefault("review", "pending")
    out.setdefault("archived", False)
    return out


def _media_file(post_id: str, kind: str, name: str) -> Optional[Path]:
    """The file on disk, or None. A copy that is missing (a post made before
    copies were made at drawing time) is made once, here, and kept."""
    out = POSTS_DIR / post_id / "out"
    if kind == "zip":
        if name != posts_copies.ZIP_NAME:
            return None
        path = out / name
        if not path.is_file() and not (get(post_id) or {}).get("archivedIn"):   # a packed post's files are in the weekly zip
            try:
                posts_copies.make_zip(out)
            except OSError:
                return None
        return path if path.is_file() else None
    if not _MEDIA_NAME.fullmatch(name):
        return None
    stem, ext = name.rsplit(".", 1)
    if kind == "png":
        path = out / name
        return path if ext == "png" and path.is_file() else None
    folder = _MEDIA_DIRS.get(kind)
    if not folder or ext != "jpg":
        return None
    path = out / folder / name
    if not path.is_file():
        src = out / f"{stem}.png"
        if not src.is_file():
            return None
        try:
            posts_copies.make_copy(src, path, *posts_copies.KINDS[folder])
        except OSError:
            return None
    return path


def _download_name(raw: str, ext: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-.")[:60] or "post"
    return base if base.lower().endswith(f".{ext}") else f"{base}.{ext}"


@router.get(MEDIA_PREFIX + "{post_id}/{kind}/{name}", include_in_schema=False)
def posts_media(post_id: str, kind: str, name: str, request: Request, v: str = "", t: str = "", download: str = ""):
    if not re.fullmatch(r"[0-9a-f]{12}", post_id):
        return _missing()
    allowed = (_media_auth is None or _media_auth(request)
               or (t and hmac.compare_digest(t, media_token(post_id))))
    if not allowed:
        return JSONResponse({"success": False, "error": "Log in to Sage first"}, status_code=401)
    path = _media_file(post_id, kind, name)
    if not path:
        return _missing()
    ext = path.suffix.lstrip(".")
    media_type = {"jpg": "image/jpeg", "png": "image/png", "zip": "application/zip"}[ext]
    headers = {"Cache-Control": MEDIA_CACHE if v else "private, no-cache", "X-Content-Type-Options": "nosniff"}
    try:
        stat = path.stat()
    except OSError:
        return _missing()
    name_kw = {"filename": _download_name(download, ext)} if download else {}
    response = FileResponse(path, media_type=media_type, headers=headers, stat_result=stat, **name_kw)
    # A browser that already has this exact file gets an empty "not modified".
    etag = response.headers.get("etag", "")
    sent = request.headers.get("if-none-match", "")
    if etag and sent and etag in [tag.strip().removeprefix("W/") for tag in sent.split(",")]:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": headers["Cache-Control"]})
    return response
