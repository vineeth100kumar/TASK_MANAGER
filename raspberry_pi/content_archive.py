"""Every 7 days, pack the finished outputs of posted posts and reels into one dated zip, then delete the originals.

Rolling windows, not calendar weeks: the first window starts when this first ran and each next one starts 7 days
after the last, saved in DATA_DIR/sage_content_archive.json so a restart never loses or repeats one. Only OUTPUTS go
in the zip (reel mp4s, post slide PNGs): scripts, captions, thumbnails and posters stay in Sage. The zip is written
to a .part file, verified with testzip(), and only then are items marked and their big files deleted. The email says
the week was compressed; it carries no link and no attachment.

Never touches sage_brand_logos/ (logos), sage_post_pictures/ or scripts.
"""

import asyncio
import datetime
import json
import os
import re
import shutil
import sqlite3
import unicodedata
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import logstore
import notifier

STATE_FILE = notifier.DATA_DIR / "sage_content_archive.json"
ARCHIVES_DIR = notifier.DATA_DIR / "content_archives"
WINDOW = datetime.timedelta(days=7)
CHECK_EVERY = 3600
KEEP_RUNS = 20
MIN_FREE_EXTRA = 200 * 1024 * 1024
POST_DELETE = ("share", "preview", "post.zip")     # plus slide_*.png; thumb/ stays

# Test hooks
_now: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc)
_disk_free: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free


# ---------- state ----------

def load_state() -> dict:
    try:
        d = json.loads(STATE_FILE.read_text())
        if isinstance(d, dict) and d.get("windowStart"):
            d.setdefault("runs", [])
            return d
    except (OSError, ValueError):
        pass
    return {}


def save_state(state: dict) -> None:
    state["runs"] = state.get("runs", [])[-KEEP_RUNS:]
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, STATE_FILE)


def _parse(ts: str) -> Optional[datetime.datetime]:
    try:
        d = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    except (ValueError, TypeError):
        return None


# ---------- names ----------

def _slug(title: str, fallback: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", ascii_.lower())
    slug = "-".join(words)[:40].strip("-")
    return slug or fallback


def _project_part(name: Optional[str]) -> str:
    words = re.findall(r"[A-Za-z0-9]+", (name or "").replace("&", " and "))
    return "-".join(words) or "No-project"


def archive_name(item: dict, project_name: Optional[str], tz) -> str:
    """`2026-11-28_where-did-jio-money-go_Mind-Deeds`: the day it was made, a short title, the project."""
    made = _parse(item.get("finishedAt") or item.get("createdAt") or "") or _now()
    return f"{made.astimezone(tz).date().isoformat()}_{_slug(item.get('title', ''), str(item.get('id', 'item')))}_{_project_part(project_name)}"


# ---------- reading the pieces ----------

def _rows(table: str, db_path: str) -> List[dict]:
    conn = sqlite3.connect(db_path)
    try:
        return [json.loads(r[0]) for r in conn.execute(f"SELECT payload FROM {table}")]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _project_names(db_path: str) -> Dict[str, str]:
    out = {}
    try:
        conn = sqlite3.connect(db_path)
        for (payload,) in conn.execute("SELECT payload FROM projects"):
            p = json.loads(payload)
            out[str(p.get("id"))] = str(p.get("name") or "")
        conn.close()
    except (sqlite3.Error, ValueError):
        pass
    return out


def due_items(kind: str, rows: List[dict], end: datetime.datetime) -> List[dict]:
    out = []
    for r in rows:
        if not r.get("posted") or r.get("archivedIn") or r.get("wontPost"):
            continue
        when = _parse(r.get("postedAt") or "")
        if when is not None and when >= end:
            continue
        out.append(r)
    return out


def _files_for(kind: str, item: dict, posts_dir: Path, reels_dir: Path) -> List[Path]:
    if kind == "reel":
        p = reels_dir / item["id"] / "out" / "reel.mp4"
        return [p] if p.is_file() else []
    out = posts_dir / item["id"] / "out"
    return sorted(out.glob("slide_*.png")) if out.is_dir() else []


# ---------- packing ----------

def pack_window(start: datetime.datetime, end: datetime.datetime, db_path: str, posts_dir: Path, reels_dir: Path,
                tz, mark: Callable[[str, dict], None]) -> Optional[dict]:
    """Pack one window. Returns the run record, None when there was nothing to pack, or raises on a failure
    (nothing is marked or deleted in that case)."""
    names = _project_names(db_path)
    picked: List[Tuple[str, dict, List[Path], str]] = []
    used: set = set()
    for kind, table in (("post", "posts"), ("reel", "reels")):
        for item in due_items(kind, _rows(table, db_path), end):
            files = _files_for(kind, item, posts_dir, reels_dir)
            if not files:
                continue
            base = archive_name(item, names.get(str(item.get("projectId") or "")), tz)
            n, name = 1, base
            while name in used:
                n += 1
                name = f"{base}-{n}"
            used.add(name)
            picked.append((kind, item, files, name))
    if not picked:
        return None
    total = sum(f.stat().st_size for _, _, files, _ in picked for f in files)
    ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)
    if _disk_free(ARCHIVES_DIR) < total * 1.1 + MIN_FREE_EXTRA:
        raise OSError("not enough free disk space to pack this week")
    s_local, e_local = start.astimezone(tz).date(), (start + WINDOW - datetime.timedelta(days=1)).astimezone(tz).date()
    zip_name = f"sage-content_{s_local.isoformat()}_to_{e_local.isoformat()}.zip"
    dest, part = ARCHIVES_DIR / zip_name, ARCHIVES_DIR / (zip_name + ".part")
    try:
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_STORED) as z:
            for kind, item, files, name in picked:
                for f in files:
                    inner = f"reels/{name}.mp4" if kind == "reel" else f"posts/{name}/{f.name}"
                    z.write(f, inner)
        with zipfile.ZipFile(part) as z:
            if z.testzip() is not None:
                raise OSError("the zip did not pass its check")
        os.replace(part, dest)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    freed = 0
    now = _now().isoformat()
    for kind, item, files, name in picked:
        item["archivedIn"], item["archivedFilesAt"] = zip_name, now
        mark(kind, item)                   # the app sees "packed" before the files go
        freed += _delete_originals(kind, item, posts_dir, reels_dir)
    return {"start": start.isoformat(), "end": end.isoformat(), "zip": zip_name,
            "posts": sum(1 for k, *_ in picked if k == "post"), "reels": sum(1 for k, *_ in picked if k == "reel"),
            "bytes": dest.stat().st_size, "freed": freed, "emailed": False}


def _delete_originals(kind: str, item: dict, posts_dir: Path, reels_dir: Path) -> int:
    freed = 0

    def rm(p: Path) -> None:
        nonlocal freed
        try:
            if p.is_dir():
                freed += sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
                shutil.rmtree(p)
            elif p.is_file():
                freed += p.stat().st_size
                p.unlink()
        except OSError as e:
            logstore.warn("posts", f"Could not delete {p}: {e}")

    if kind == "reel":
        rm(reels_dir / item["id"] / "out" / "reel.mp4")
    else:
        out = posts_dir / item["id"] / "out"
        for f in out.glob("slide_*.png"):
            rm(f)
        for name in POST_DELETE:
            rm(out / name)
    return freed


# ---------- the loop ----------

def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _send_email(run: dict, start: datetime.datetime, tz) -> bool:
    prefs = notifier.get_prefs()
    if not notifier.email_ready(prefs):
        return False
    s = start.astimezone(tz)
    e = (start + WINDOW - datetime.timedelta(days=1)).astimezone(tz)
    span = f"{s.day} {s.strftime('%b')} – {e.day} {e.strftime('%b')}"
    parts = []
    if run["posts"]:
        parts.append(f"{run['posts']} post{'s' if run['posts'] != 1 else ''}")
    if run["reels"]:
        parts.append(f"{run['reels']} reel{'s' if run['reels'] != 1 else ''}")
    text = (f"{' and '.join(parts)} from {span} were packed into {run['zip']} ({_human(run['bytes'])}) on the Pi. "
            f"Freed {_human(run['freed'])}.")
    notifier.send_email(prefs, f"Sage: this week's content was compressed ({span})", text, f"<p>{text}</p>")
    return True


def _mark(kind: str, item: dict) -> None:
    """Save the archive fields onto the freshest copy, so an edit made while packing is not lost."""
    import posts
    import reels
    mod = posts if kind == "post" else reels
    fresh = mod.get(item["id"]) or item
    fresh.update(archivedIn=item["archivedIn"], archivedFilesAt=item["archivedFilesAt"])
    mod.save(fresh)


def run_due(db_path: str, posts_dir: Path, reels_dir: Path) -> List[dict]:
    """Archive every window that has ended. Saves state after each window; stops at the first failure and retries next hour."""
    now = _now()
    state = load_state()
    if not state:
        save_state({"windowStart": now.isoformat(), "runs": []})
        return []
    tz = notifier._tz(notifier.get_prefs())
    runs: List[dict] = []
    start = _parse(state["windowStart"]) or now
    while now >= start + WINDOW:
        try:
            rec = pack_window(start, start + WINDOW, db_path, posts_dir, reels_dir, tz, _mark)
        except Exception as e:
            logstore.warn("posts", f"Weekly content archive failed, will retry: {e}")
            break
        if rec:
            try:
                rec["emailed"] = _send_email(rec, start, tz)
            except Exception as e:
                logstore.warn("posts", f"Weekly archive email failed: {e}")
            state["runs"].append(rec)
            runs.append(rec)
            logstore.info("posts", f"Packed {rec['posts']} posts and {rec['reels']} reels into {rec['zip']}")
        start += WINDOW
        state["windowStart"] = start.isoformat()
        save_state(state)
    return runs


def health() -> dict:
    state = load_state()
    start = _parse(state.get("windowStart", "")) if state else None
    last = (state.get("runs") or [None])[-1] if state else None
    return {"windowStart": state.get("windowStart") if state else None,
            "nextAt": (start + WINDOW).isoformat() if start else None,
            "lastZip": last["zip"] if last else None, "lastEmailed": last["emailed"] if last else None}


async def run() -> None:
    """The background loop, started with the server."""
    import posts
    import reels
    import system_health
    while True:
        try:
            await asyncio.to_thread(run_due, posts.DB_PATH, posts.POSTS_DIR, reels.REELS_DIR)
        except Exception as e:
            logstore.warn("posts", f"Content archive check failed: {e}")
        system_health.beat(CHECK_EVERY)
        await asyncio.sleep(CHECK_EVERY)
