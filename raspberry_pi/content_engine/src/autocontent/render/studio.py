"""The `studio` style: every slide of a shop post, drawn from the project's brand kit.

The brand kit arrives as brand["studio"] (written by Sage from the project; see posts.py) with colours, a
font pair, a footer line, a WhatsApp/button text and the path of the logo file. The logo is only READ here:
it is drawn exactly as uploaded (no resize on disk, no recolour, no crop).
"""

import html
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..settings import FONTS_DIR
from ..spec.studio import STUDIO_TYPES

DEFAULT_KIT = {"bg": "#F6EFE4", "ink": "#1D1D1B", "accent": "#C81D63", "soft": "#FFD66E", "fontPair": "rounded"}

# font pair -> (display family, file, weights, display weight, uppercase?) and the body (family, file)
FONT_PAIRS: Dict[str, Dict[str, Any]] = {
    "rounded": {"display": ("Fredoka", "fredoka.ttf", "300 700"), "weight": 700, "case": "none", "body": ("Inter", "Inter-Variable.ttf")},
    "warm-serif": {"display": ("Fraunces", "fraunces.ttf", "100 900"), "weight": 600, "case": "none", "body": ("Inter", "Inter-Variable.ttf")},
    "editorial": {"display": ("DM Serif Display", "dmserifdisplay.ttf", "400"), "weight": 400, "case": "none", "body": ("Inter", "Inter-Variable.ttf")},
    "fashion": {"display": ("Bodoni Moda", "bodonimoda.ttf", "400 900"), "weight": 700, "case": "none", "body": ("Inter", "Inter-Variable.ttf")},
    "sport": {"display": ("Anton", "anton.ttf", "400"), "weight": 400, "case": "uppercase", "body": ("Archivo", "archivo.ttf")},
    "tech": {"display": ("Sora", "sora.ttf", "100 800"), "weight": 700, "case": "none", "body": ("Inter", "Inter-Variable.ttf")},
}
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}


def esc(text: Any) -> str:
    """Escape, then draw ==marked== or **bold** words in the accent colour."""
    s = html.escape(str(text if text is not None else ""), quote=True)
    return re.sub(r"(?:==|\*\*)(.+?)(?:==|\*\*)", r"<em>\1</em>", s)


def _esc_deep(v: Any) -> Any:
    if isinstance(v, str):
        return esc(v)
    if isinstance(v, list):
        return [_esc_deep(x) for x in v]
    if isinstance(v, dict):
        return {k: (x if k in ("hex", "x", "y", "image_url", "url", "type", "off", "hot") else _esc_deep(x)) for k, x in v.items()}
    return v


def logo_data_url(path: str) -> str:
    """The logo as a data URL, read-only. '' when there is none or it cannot be read."""
    import base64
    try:
        p = Path(path)
        if not path or not p.is_file():
            return ""
        return f"data:{_MIME.get(p.suffix.lower(), 'image/png')};base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return ""


def _font_face(family: str, file: str, weights: str) -> str:
    import base64
    p = FONTS_DIR / file
    if not p.is_file():
        return ""
    url = "data:font/truetype;base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    return f"@font-face {{ font-family: '{family}'; src: url('{url}') format('truetype'); font-weight: {weights}; font-style: normal; }}\n"


def kit_from_brand(brand: Dict[str, Any], renderer) -> Dict[str, Any]:
    raw = dict((brand or {}).get("studio") or {})
    cfg = renderer.style_config.colors
    kit = {
        "bg": raw.get("bg") if _HEX.match(str(raw.get("bg") or "")) else cfg.background or DEFAULT_KIT["bg"],
        "ink": raw.get("ink") if _HEX.match(str(raw.get("ink") or "")) else cfg.ink_black or DEFAULT_KIT["ink"],
        "accent": raw.get("accent") if _HEX.match(str(raw.get("accent") or "")) else cfg.accent or DEFAULT_KIT["accent"],
        "soft": raw.get("soft") if _HEX.match(str(raw.get("soft") or "")) else DEFAULT_KIT["soft"],
        "fontPair": raw.get("fontPair") if raw.get("fontPair") in FONT_PAIRS else DEFAULT_KIT["fontPair"],
        "name": str(raw.get("name") or brand.get("page_name") or "")[:60],
        "footer": str(raw.get("footer") or "")[:90],
        "whatsapp": str(raw.get("whatsapp") or "")[:40],
        "logo": str(raw.get("logo") or ""),
        "logo_pill": raw.get("logoBackground") == "pill",
    }
    return kit


def _plain_slide(s: Dict[str, Any]) -> Dict[str, Any]:
    """An older slide type as the generic studio slide (headline, number, body, bullets, picture)."""
    t = s.get("type")
    out: Dict[str, Any] = {"type": "plain", "headline": s.get("headline", ""), "kicker": s.get("kicker", ""), "alt": s.get("alt", "")}
    body = s.get("body", "")
    bullets: List[str] = list(s.get("bullets") or [])
    if t == "stat":
        out["number"] = s.get("number", "")
    elif t == "quote":
        out["headline"] = body or s.get("headline", "")
        body = ""
        out["author"] = s.get("author", "")
    elif t == "list":
        bullets = [str(i) for i in (s.get("items") or [])]
    elif t == "table":
        tb = s.get("table") or {}
        cols = tb.get("columns") or []
        bullets = [" – ".join(str(c) for c in r) for r in (tb.get("rows") or [])][:6]
        if cols and not body:
            body = " / ".join(str(c) for c in cols)
    elif t == "chart":
        bullets = [f"{l}: {v}" for l, v in zip(s.get("labels") or [], s.get("values") or [])][:6] or \
                  [f"{p.get('label')}: {p.get('value')}" for p in (s.get("series") or []) if isinstance(p, dict)][:6]
    elif t == "compare":
        for side in ("left", "right"):
            blk = s.get(side) or {}
            if blk.get("label"):
                bullets.append(str(blk["label"]) + ": " + ", ".join(map(str, blk.get("items") or [])))
    elif t == "cta":
        body = body or s.get("cta_pill_subtext", "")
    out["body"], out["bullets"] = body, bullets[:6]
    out["image"] = s.get("image") if t == "image" else ""
    return out


def build_html(renderer, slide: Dict[str, Any], brand: Dict[str, Any]) -> str:
    kit = kit_from_brand(brand, renderer)
    pair = FONT_PAIRS[kit["fontPair"]]
    d_fam, d_file, d_w = pair["display"]
    b_fam, b_file = pair["body"]
    faces = _font_face(d_fam, d_file, d_w)
    if b_fam != d_fam:
        faces += _font_face(b_fam, b_file, "100 900")
    with open(renderer.style_dir / "base.css", "r", encoding="utf-8") as f:
        base = f.read()
    css = (renderer.style_config.to_css_variables() + "\n" + faces
           + f":root {{ --bg: {kit['bg']}; --ink: {kit['ink']}; --accent: {kit['accent']}; --soft: {kit['soft']};"
             f" --font-display: '{d_fam}'; --font-body: '{b_fam}'; --display-weight: {pair['weight']}; --display-case: {pair['case']}; }}\n"
           + base)
    stype = slide.get("type")
    st = dict(slide) if stype in STUDIO_TYPES else _plain_slide(slide)
    ref = st.get("image")
    st["image_url"] = renderer._image_url(ref, None) if ref else ""
    for it in st.get("opts") or []:
        it["url"] = renderer._image_url(it.get("pic"), None) if it.get("pic") else ""
    st = _esc_deep(st)
    template = renderer.jinja_env.get_template(f"{st['type']}.html")
    kit_ctx = {k: esc(v) if k in ("name", "footer", "whatsapp") else v for k, v in kit.items()}
    kit_ctx["logo_url"] = logo_data_url(kit["logo"])
    return template.render(st=st, kit=kit_ctx, base_css=css)


FIT_STEP = """
() => {
  const bad = [];
  document.querySelectorAll('[data-fit]').forEach((el, i) => {
    const [w, h, mn, mx] = el.dataset.fit.split(',').map(Number);
    el.id = el.id || ('fit' + i);
    const r = window.fitText('#' + el.id, w, h, mn, mx);
    if (!r.success) bad.push(r.reason);
  });
  return bad.length ? { success: false, reason: bad.join('; ') } : { success: true };
}
"""


def layout_steps() -> List[Tuple[str, str]]:
    return [(FIT_STEP, "text")]
