"""
gallery.py - the away-mode gallery for LUMO.

When the phone leaves home the clock switches from its usual face to a
gallery that cycles through quotes, completed-task memories and uploaded
photos.  Each slide is rendered as a 320×240 RGB565 image and streamed to
the MEMORY screen in strips the clock already knows how to draw (the same
protocol the old LUMO memories used: 0xAA 0xCC header).

Content sources, all read through Sage:
- Built-in quotes  – a curated set shipped with the module.
- Completed items  – titles of tasks finished in the last week ("You finished").
- Notes snippets   – short extracts from the user's notes.
- Photos           – images uploaded to Sage's static/memories/library/.

The gallery is controlled by the `gallery` key in desk settings (see
settings.py): enabled, intervalSeconds, sources list.
"""

import datetime
import json
import logging
import os
import random
import struct
from pathlib import Path
from typing import Any, Awaitable, Callable, List, Optional

import item_shape
import notifier

log = logging.getLogger("desk.gallery")

DATA_DIR = Path(os.getenv("SAGE_DB_PATH", "sage_sync.db")).resolve().parent
PHOTOS_DIR = Path(os.getenv("SAGE_GALLERY_DIR", str(DATA_DIR / "gallery_photos")))

MAX_GALLERY_BYTES = 1 * 1024 * 1024 * 1024  # 1 GB cap for the photo directory

# --- Image encoding for the clock's MEMORY screen ---

WIDTH, HEIGHT = 320, 240
STRIP_H = 20  # rows per strip (matches the firmware's stripBuf)


def _rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def encode_strip(y_off: int, strip_h: int, pixels: bytes) -> bytes:
    """One strip for the clock: header [0xAA, 0xCC, y_off_lo, y_off_hi,
    strip_h_lo, strip_h_hi, w_lo, w_hi] then RGB565 little-endian pixels."""
    header = bytes([0xAA, 0xCC]) + struct.pack("<HHH", y_off, strip_h, WIDTH)
    return header + pixels


def image_to_strips(image) -> list:
    """A Pillow Image (any size) → list of binary strips for the clock."""
    from PIL import Image
    img = image.convert("RGB").resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    raw = img.tobytes()
    strips = []
    for y in range(0, HEIGHT, STRIP_H):
        h = min(STRIP_H, HEIGHT - y)
        body = bytearray()
        for row in range(y, y + h):
            for x in range(WIDTH):
                idx = (row * WIDTH + x) * 3
                r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
                body += struct.pack("<H", _rgb565(r, g, b))
        strips.append(encode_strip(y, h, bytes(body)))
    return strips


def enforce_cap(photos_dir: Path = PHOTOS_DIR, cap: int = MAX_GALLERY_BYTES) -> int:
    """Delete oldest photos until the directory is under *cap* bytes. Returns bytes freed."""
    if not photos_dir.is_dir():
        return 0
    exts = {".jpg", ".jpeg", ".png", ".bmp"}
    files = sorted(
        (f for f in photos_dir.iterdir() if f.suffix.lower() in exts),
        key=lambda f: f.stat().st_mtime,
    )
    total = sum(f.stat().st_size for f in files)
    freed = 0
    while total > cap and files:
        oldest = files.pop(0)
        sz = oldest.stat().st_size
        oldest.unlink()
        total -= sz
        freed += sz
        log.info("Gallery cap: removed %s (%d KB)", oldest.name, sz // 1024)
    return freed


def save_photo(raw: bytes, name: str, photos_dir: Path = PHOTOS_DIR) -> Path:
    """Resize to display size, save as JPEG, and enforce the 1 GB cap."""
    from PIL import Image
    import io

    photos_dir.mkdir(parents=True, exist_ok=True)

    img = Image.open(io.BytesIO(raw)).convert("RGB")
    ratio = max(WIDTH / img.width, HEIGHT / img.height)
    img = img.resize((int(img.width * ratio), int(img.height * ratio)), Image.Resampling.LANCZOS)
    left = (img.width - WIDTH) // 2
    top = (img.height - HEIGHT) // 2
    img = img.crop((left, top, left + WIDTH, top + HEIGHT))

    stem = Path(name).stem
    dest = photos_dir / f"{stem}.jpg"
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    dest.write_bytes(buf.getvalue())

    enforce_cap(photos_dir)
    return dest


# --- Built-in quotes ---

QUOTES = [
    ("The best time to plant a tree was 20 years ago.\nThe second best time is now.", "Chinese Proverb"),
    ("Do what you can, with what you have,\nwhere you are.", "Theodore Roosevelt"),
    ("It does not matter how slowly you go\nas long as you do not stop.", "Confucius"),
    ("The only way to do great work\nis to love what you do.", "Steve Jobs"),
    ("In the middle of difficulty\nlies opportunity.", "Albert Einstein"),
    ("Simplicity is the ultimate\nsophistication.", "Leonardo da Vinci"),
    ("Everything you've ever wanted\nis on the other side of fear.", "George Addair"),
    ("What we think, we become.", "Buddha"),
    ("The future belongs to those\nwho believe in the beauty of their dreams.", "Eleanor Roosevelt"),
    ("Stay hungry. Stay foolish.", "Steve Jobs"),
    ("Not all those who wander\nare lost.", "J.R.R. Tolkien"),
    ("Be yourself; everyone else\nis already taken.", "Oscar Wilde"),
    ("The journey of a thousand miles\nbegins with a single step.", "Lao Tzu"),
    ("Act as if what you do\nmakes a difference. It does.", "William James"),
    ("Happiness is not something\nready-made. It comes from\nyour own actions.", "Dalai Lama"),
    ("Life is what happens\nwhen you're busy making\nother plans.", "John Lennon"),
    ("Turn your wounds into wisdom.", "Oprah Winfrey"),
    ("The mind is everything.\nWhat you think, you become.", "Buddha"),
    ("The only impossible journey\nis the one you never begin.", "Tony Robbins"),
    ("If you want to lift yourself up,\nlift up someone else.", "Booker T. Washington"),
]


# --- Text-to-image rendering ---

# The clock's card (lumo/esp32_client/display.h): what the case window shows,
# inside the Even Frame's black border when that is on.
FRAME_SIDE, FRAME_VERT = 18, 20
DEFAULT_SCREEN = {"left": 6, "right": 0, "top": 0, "bottom": 4, "frame": False}

# The warm dark gradient, and the text on it.
GRADIENT_LEFT, GRADIENT_RIGHT, GRADIENT_FOOT = (88, 62, 72), (40, 46, 78), (18, 18, 30)
INK, MUTED, GREEN = (240, 238, 244), (206, 190, 200), (120, 224, 160)

_BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
_FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF", "/usr/share/fonts/dejavu-sans-fonts")


def card_rect(screen: dict) -> tuple:
    """(x, y, w, h) of the card for these "screen" settings."""
    s = {**DEFAULT_SCREEN, **(screen or {})}
    x, y = s["left"], s["top"]
    if not s["frame"]:
        return x, y, WIDTH - x - s["right"], HEIGHT - y - s["bottom"]
    x, y = x + FRAME_SIDE, y + FRAME_VERT
    return x, y, WIDTH - s["right"] - x, HEIGHT - s["bottom"] - FRAME_VERT - y


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for folder in _FONT_DIRS:
        path = os.path.join(folder, name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def _card(screen: Optional[dict]):
    """A black 320x240 image with the gradient card on it, and its rectangle.
    Dithered, as the panel's 16-bit colour would otherwise band it."""
    from PIL import Image
    x0, y0, w, h = card_rect(screen or {})
    img = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    px = img.load()
    for y in range(h):
        v = y / max(1, h - 1)
        for x in range(w):
            u = x / max(1, w - 1)
            dither = _BAYER[y & 3][x & 3] / 16
            colour = []
            for left, right, foot, step in zip(GRADIENT_LEFT, GRADIENT_RIGHT, GRADIENT_FOOT, (8, 4, 8)):
                top = left + (right - left) * u
                colour.append(min(255, int(top + (foot - top) * v + dither * step)))
            px[x0 + x, y0 + y] = tuple(colour)
    return img, (x0, y0, w, h)


def _wrap(draw, text: str, font, width: int) -> list:
    """`text` in lines no wider than `width`, keeping its own line breaks. A
    word too long for a line is cut into pieces."""
    lines = []
    for paragraph in text.split("\n"):
        current = ""
        for word in paragraph.split():
            test = f"{current} {word}".strip()
            if draw.textlength(test, font=font) <= width:
                current = test
                continue
            if current:
                lines.append(current)
            while draw.textlength(word, font=font) > width and len(word) > 1:
                n = len(word) - 1
                while n > 1 and draw.textlength(word[:n], font=font) > width:
                    n -= 1
                lines.append(word[:n])
                word = word[n:]
            current = word
        if current:
            lines.append(current)
    return lines


def _render_slide(text: str, footer: str = "", label: str = "", label_color: tuple = MUTED,
                  screen: Optional[dict] = None) -> "Image":
    """Big text, left aligned and centred in the card's height, with a small
    label above it and a small line under it. The text shrinks to fit."""
    from PIL import ImageDraw
    img, (x, y, w, h) = _card(screen)
    draw = ImageDraw.Draw(img)
    pad, width = 22, w - 44
    above, below = (24 if label else 0), (30 if footer else 0)
    # The text's own line breaks are kept when every line fits as it is, else
    # it is wrapped afresh.
    own = text.split("\n")
    for size in (22, 20, 18):
        font = _font(size)
        line_h = size + 6
        if len(own) > 1 and all(draw.textlength(t, font=font) <= width for t in own) \
                and len(own) * line_h + above + below <= h - 32:
            text_lines = own
            break
    else:
        text_lines = None
    for size in ((size,) if text_lines else (22, 20, 18, 16, 14)):
        font = _font(size)
        line_h = size + 6
        lines = text_lines or _wrap(draw, " ".join(own), font, width)
        if len(lines) * line_h + above + below <= h - 32:
            break
    else:
        room = max(1, (h - 32 - above - below) // line_h)
        if len(lines) > room:
            lines = lines[:room]
            lines[-1] = lines[-1][:-3].rstrip() + "..."
    top = y + (h - (len(lines) * line_h + above + below)) // 2

    def one_line(value: str, font) -> str:
        if draw.textlength(value, font=font) <= width:
            return value
        while value and draw.textlength(value + "...", font=font) > width:
            value = value[:-1]
        return value.rstrip() + "..."

    if label:
        small = _font(12, bold=True)
        draw.text((x + pad, top), one_line(label, small), fill=label_color, font=small)
        top += above
    for line in lines:
        draw.text((x + pad, top), line, fill=INK, font=font)
        top += line_h
    if footer:
        small = _font(13)
        draw.text((x + pad, top + 10), one_line(footer, small), fill=MUTED, font=small)
    return img


def _render_photo_slide(image_path: str) -> Optional["Image"]:
    """Load and resize a photo to fill the screen."""
    try:
        from PIL import Image, ImageEnhance
        img = Image.open(image_path).convert("RGB")
        # Cover crop: resize to fill 320×240 and centre-crop
        ratio = max(WIDTH / img.width, HEIGHT / img.height)
        new_w = int(img.width * ratio)
        new_h = int(img.height * ratio)
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        left = (new_w - WIDTH) // 2
        top = (new_h - HEIGHT) // 2
        img = img.crop((left, top, left + WIDTH, top + HEIGHT))
        # Slight warmth for the small TFT
        try:
            img = ImageEnhance.Color(img).enhance(1.1)
        except Exception:
            pass
        return img
    except Exception as e:
        log.debug("Could not load photo %s: %s", image_path, e)
        return None


# --- Content ---

MEMORY_DAYS = 7   # how far back finished tasks come from
PRIVATE_NOTE_FLAGS = ("isHidden", "locked", "isLocked", "isPrivate", "private")


def load_notes() -> List[dict]:
    """Sage's notes, as stored."""
    conn = notifier._connect()
    try:
        rows = conn.execute("SELECT payload FROM entities WHERE table_name = 'notes' AND deleted = 0").fetchall()
    finally:
        conn.close()
    notes = []
    for (payload,) in rows:
        try:
            notes.append(json.loads(payload))
        except ValueError:
            continue
    return notes


def plain_note(note: dict) -> bool:
    """One the gallery may show: written text (not a report, code or thought
    map) that isn't locked, hidden or private."""
    return (not note.get("kind") and not note.get("deletedAt")
            and not any(item_shape._truthy(note.get(flag)) for flag in PRIVATE_NOTE_FLAGS))


# --- Gallery engine ---

class Gallery:
    """Cycles through slides while you're away. The desk calls `start` when
    the phone leaves and `stop` when it comes back; `tick` advances the
    slide on the interval."""

    def __init__(
        self,
        send_binary: Callable[[bytes], Awaitable[bool]],
        send_json: Callable[[dict], Awaitable[bool]],
        completed: Callable[[], List[dict]],
        notes: Callable[[], List[dict]] = load_notes,
        photos_dir: str = "",
    ) -> None:
        self.send_binary = send_binary
        self.send_json = send_json
        self.completed = completed
        self.notes = notes
        self.screen: dict = {}
        self.placed: Callable[[], bool] = lambda: False   # set by the desk: the clock draws slides as they are (2.25+)
        self.photos_dir = photos_dir
        self.active = False
        self.slides: List[dict] = []  # {"type": "quote"|"memory"|"photo", ...}
        self.index = 0
        self.interval = 30  # seconds between slides
        self.sources = ["quotes", "memories", "photos"]

    def configure(self, settings: dict, screen: Optional[dict] = None) -> None:
        """Apply the gallery section from desk settings, and the case window."""
        self.screen = screen or {}
        self.interval = max(10, settings.get("intervalSeconds", 30))
        self.sources = settings.get("sources", ["quotes", "memories", "photos"])

    def _build_slides(self) -> List[dict]:
        """Collect content and interleave: image, quote, image, quote, ..."""
        images: List[dict] = []
        quotes: List[dict] = []

        if "quotes" in self.sources:
            for text, author in QUOTES:
                quotes.append({"type": "quote", "text": text, "author": author})

        if "memories" in self.sources:
            try:
                done = [it for it in self.completed() if it.get("title") and not item_shape.is_hidden(it)]
                for it in done[-15:]:
                    date_str = ""
                    if it.get("completedAt"):
                        date_str = str(it["completedAt"])[:10]
                    elif it.get("dueDate"):
                        date_str = str(it["dueDate"])
                    images.append({"type": "memory", "title": it["title"], "date": date_str})
            except Exception as e:
                log.debug("Could not load completed items for gallery: %s", e)

        if "photos" in self.sources and self.photos_dir:
            try:
                lib_dir = self.photos_dir
                if os.path.isdir(lib_dir):
                    for fname in sorted(os.listdir(lib_dir)):
                        if fname.lower().endswith((".jpg", ".jpeg", ".png", ".bmp")):
                            images.append({"type": "photo", "path": os.path.join(lib_dir, fname)})
            except Exception as e:
                log.debug("Could not scan photos for gallery: %s", e)

        if "notes" in self.sources:
            try:
                for note in filter(plain_note, self.notes()):
                    content = (note.get("content") or "").strip()
                    title = note.get("title") or ""
                    if content and len(content) < 200 and title:
                        images.append({"type": "note", "title": title, "text": content[:150]})
            except Exception:
                pass

        random.shuffle(images)
        random.shuffle(quotes)

        # Interleave: image, quote, image, quote, ...
        slides: List[dict] = []
        qi = 0
        for i, img in enumerate(images):
            slides.append(img)
            if quotes:
                slides.append(quotes[qi % len(quotes)])
                qi += 1
        # If no images but quotes exist, just show quotes
        if not images and quotes:
            slides = quotes
        # If images but no quotes, images are already in slides without interleaving

        return slides or [{"type": "quote", "text": "Your room is waiting\nfor you to come back.", "author": "Sage"}]

    def start(self) -> None:
        """Begin gallery mode: build the slide list and mark active."""
        self.slides = self._build_slides()
        self.index = 0
        self.active = True
        log.info("Gallery started with %d slides (sources: %s)", len(self.slides), ", ".join(self.sources))

    def stop(self) -> None:
        """Stop gallery mode."""
        self.active = False
        self.slides = []
        log.info("Gallery stopped")

    async def show_current(self) -> None:
        """Render and send the current slide to the clock."""
        if not self.slides:
            return
        slide = self.slides[self.index % len(self.slides)]
        try:
            img = await self._render(slide)
            if img is None:
                return
            # Send caption
            caption = self._caption(slide)
            meta = {"cmd": "MEMORY_META", "caption": caption}
            if self.placed() and slide["type"] != "photo":
                meta["placed"] = True
            await self.send_json(meta)
            # Send image strips
            strips = image_to_strips(img)
            for strip in strips:
                if not await self.send_binary(strip):
                    return
        except Exception:
            log.exception("Gallery: failed to render slide %d", self.index)

    async def advance(self) -> None:
        """Move to the next slide and show it."""
        if not self.slides:
            return
        self.index = (self.index + 1) % len(self.slides)
        # Rebuild every full cycle to pick up new content
        if self.index == 0:
            self.slides = self._build_slides()
        await self.show_current()

    async def _render(self, slide: dict) -> Optional[Any]:
        """Render a slide dict to a Pillow Image, off the event loop."""
        import asyncio
        stype = slide["type"]
        # An older clock squeezes the picture's width into its window itself.
        screen = self.screen if self.placed() else {**self.screen, "left": 0, "right": 0, "frame": False}
        if stype == "quote":
            return await asyncio.to_thread(_render_slide, slide["text"], slide.get("author", ""), screen=screen)
        elif stype == "memory":
            return await asyncio.to_thread(_render_slide, slide["title"], _day(slide.get("date", "")),
                                           "You finished", GREEN, screen)
        elif stype == "note":
            return await asyncio.to_thread(_render_slide, slide["text"], label=slide.get("title", ""), screen=screen)
        elif stype == "photo":
            return await asyncio.to_thread(_render_photo_slide, slide["path"])
        return None

    def _caption(self, slide: dict) -> str:
        """The strip the clock draws over the foot of the picture. Only photos
        take one: the other slides carry their own words."""
        if slide["type"] == "photo":
            return os.path.splitext(os.path.basename(slide["path"]))[0][:23]
        return ""


def _day(date: str) -> str:
    """"2026-10-06" as "6 Oct"."""
    try:
        d = datetime.date.fromisoformat(date[:10])
    except ValueError:
        return ""
    return f"{d.day} {d:%b}"
