"""A commercial project's logo: uploaded once, stored exactly as uploaded, only ever replaced by a new upload.

Stored at DATA_DIR/sage_brand_logos/<projectId>/logo-<v>.<ext>. Nothing else in Sage reads-writes-deletes this
folder: posted cleanup, the weekly archive, post deletes and redraws never touch it (posts.brand_kit only reads it).
The project's `brand.logo` ({file, v, w, h}) in the synced record points at it; the app saves that after the upload.
"""

import io
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

import notifier

LOGOS_DIR = notifier.DATA_DIR / "sage_brand_logos"
MAX_BYTES = 5 * 1024 * 1024
EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
router = APIRouter()


def _bad(message: str, code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=code, content={"success": False, "error": message})


def check_svg(data: bytes) -> None:
    """Refuse an SVG that could run code or load something from the web (it is drawn in Chromium)."""
    low = data.lower()
    if b"<!doctype" in low or b"<!entity" in low:
        raise ValueError("That SVG has a DOCTYPE or entity, which is not allowed.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("That SVG could not be read.") from None
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1].lower()
        if tag in ("script", "foreignobject", "iframe", "object", "embed"):
            raise ValueError(f"An SVG logo cannot contain <{tag}>.")
        for k, v in el.attrib.items():
            name = k.rsplit("}", 1)[-1].lower()
            if name.startswith("on"):
                raise ValueError("An SVG logo cannot contain event handlers.")
            if name == "href" and not str(v).startswith("#"):
                raise ValueError("An SVG logo cannot link to anything outside itself.")
            if "javascript:" in str(v).lower() or re.search(r"url\(\s*['\"]?https?:", str(v), re.I):
                raise ValueError("An SVG logo cannot load anything from the web.")


def _size(ext: str, data: bytes) -> tuple:
    if ext == ".svg":
        root = ET.fromstring(data)
        def num(x):
            m = re.match(r"^\s*([\d.]+)", x or "")
            return float(m.group(1)) if m else 0
        w, h = num(root.get("width")), num(root.get("height"))
        if not (w and h) and root.get("viewBox"):
            parts = re.split(r"[ ,]+", root.get("viewBox").strip())
            if len(parts) == 4:
                w, h = float(parts[2]), float(parts[3])
        return int(w or 0), int(h or 0)
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        im.verify()
    with Image.open(io.BytesIO(data)) as im:
        return im.size


def current(project_id: str) -> Optional[Path]:
    d = LOGOS_DIR / project_id
    files = sorted(d.glob("logo-*"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0)) if d.is_dir() else []
    return files[-1] if files else None


def save_logo(project_id: str, filename: str, data: bytes) -> dict:
    """Store the bytes exactly as uploaded as the next version; remove older versions only after the new file is written."""
    if not _ID.match(project_id or ""):
        raise ValueError("Bad project id.")
    ext = Path(filename or "").suffix.lower()
    if ext not in EXTS:
        raise ValueError("A logo must be PNG, JPG, WEBP or SVG.")
    if len(data) > MAX_BYTES:
        raise ValueError("That logo is larger than 5 MB.")
    try:
        if ext == ".svg":
            check_svg(data)
        w, h = _size(ext, data)
    except ValueError:
        raise
    except Exception:
        raise ValueError("That file is not a readable picture.") from None
    old = current(project_id)
    v = (int(re.sub(r"\D", "", old.stem) or 0) + 1) if old else 1
    folder = LOGOS_DIR / project_id
    folder.mkdir(parents=True, exist_ok=True)
    name = f"logo-{v}{'.jpg' if ext == '.jpeg' else ext}"
    (folder / name).write_bytes(data)
    for p in folder.glob("logo-*"):
        if p.name != name:
            p.unlink(missing_ok=True)
    return {"file": name, "v": v, "w": w, "h": h}


@router.put("/api/projects/{project_id}/logo")
async def logo_put(project_id: str, request: Request):
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        return _bad("Choose a logo file.")
    try:
        info = save_logo(project_id, getattr(f, "filename", "") or "", await f.read())
    except ValueError as e:
        return _bad(str(e))
    return {"success": True, **info}


@router.get("/api/projects/{project_id}/logo")
def logo_get(project_id: str, v: int = 0):
    path = current(project_id) if _ID.match(project_id) else None
    if not path:
        return _bad("No logo.", 404)
    return FileResponse(path, media_type=EXTS.get(path.suffix.lower(), "image/png"),
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.delete("/api/projects/{project_id}/logo")
def logo_delete(project_id: str):
    """Only the 'Remove logo' button calls this."""
    if _ID.match(project_id):
        shutil.rmtree(LOGOS_DIR / project_id, ignore_errors=True)
    return {"success": True}
