"""The 8 `studio` slide types (hero, offer, collection, details, proof, tip, byage, gift): parsing,
limits, price helpers and the fallback used when a script that has them is drawn in another style.

Each slide is read by its own small reader (repeated keys such as `item:` or `step:` become lists), so the
older single-value reader in parser.py is not involved.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

STUDIO_TYPES = ("hero", "offer", "collection", "details", "proof", "tip", "byage", "gift")
DEFAULT_AGES = ["0–3m", "3–6m", "6–12m", "1–2y", "2–4y"]

_COMMON = {"series", "kicker", "headline", "image", "alt", "cta", "search"}
# field -> accepted spellings
ALIASES = {
    "headline": ("headline", "title", "heading", "hook"), "body": ("body", "text", "description"),
    "image": ("image", "photo", "picture", "img"), "alt": ("alt",), "kicker": ("kicker", "eyebrow"),
    "series": ("series", "label"), "price": ("price",), "sizes": ("sizes", "size"), "facts": ("facts", "fact"),
    "until": ("until", "ends", "valid"), "cta": ("cta", "button"), "legal": ("legal", "terms"),
    "item": ("item", "product"), "bundle": ("bundle", "total"), "ribbon": ("ribbon", "banner"),
    "tag": ("tag", "pin"), "spec": ("spec",), "swatch": ("swatch", "colour", "color"),
    "quote": ("quote", "review"), "author": ("author", "by", "name"), "who": ("who", "role"), "stars": ("stars", "rating"),
    "step": ("step",), "save": ("save",), "age": ("age",), "ages": ("ages",), "note": ("note", "tip_note"),
    "search": ("search", "stock"),
}
_LOOKUP = {a: k for k, names in ALIASES.items() for a in names}
FIELDS = {
    "hero": _COMMON | {"body", "price", "sizes", "facts"},
    "offer": _COMMON | {"price", "until", "legal", "body"},
    "collection": _COMMON | {"item", "bundle", "ribbon"},
    "details": _COMMON | {"tag", "spec", "swatch", "sizes", "price", "body"},
    "proof": _COMMON | {"quote", "author", "who", "stars"},
    "tip": _COMMON | {"step", "save"},
    "byage": _COMMON | {"age", "ages", "item", "note"},
    "gift": _COMMON | {"item", "ribbon"},
}
REPEATED = {"item", "step", "tag", "spec", "swatch"}
_KEY = re.compile(r"^\s*(?:[-*]\s+)?([A-Za-z][A-Za-z _-]*?)\s*:\s*(.*?)\s*$")


def inr(value: Any) -> str:
    """₹ with Indian commas: 1299 -> ₹1,299 and 125000 -> ₹1,25,000. Text that is not a number is kept as written."""
    s = str(value if value is not None else "").strip().replace("₹", "").replace("Rs.", "").replace("Rs", "").replace(",", "").strip()
    if not s:
        return ""
    m = re.fullmatch(r"(\d+)(\.\d+)?", s)
    if not m:
        return str(value).strip()
    whole, frac = m.group(1), m.group(2) or ""
    if frac and set(frac[1:]) == {"0"}:
        frac = ""
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return "₹" + whole + frac


def parse_price(raw: str) -> Dict[str, str]:
    """`549` or `699 -> 549` (also →): the new price, and the struck old one when there is one."""
    parts = [p.strip() for p in re.split(r"\s*(?:->|→|=>)\s*", raw or "") if p.strip()]
    if len(parts) >= 2:
        return {"was": inr(parts[0]), "now": inr(parts[-1])}
    return {"was": "", "now": inr(parts[0]) if parts else ""}


def parse_sizes(raw: str) -> List[Dict[str, Any]]:
    out = []
    for tok in (raw or "").replace(",", " ").split():
        off, hot = tok.endswith("x") and len(tok) > 1 and not tok.endswith("xx"), tok.endswith("*")
        label = tok[:-1] if (off or hot) else tok
        out.append({"label": label, "off": off, "hot": hot})
    return out


def split_bars(value: str, n_min: int, n_max: int) -> Optional[List[str]]:
    """`a | b | c` -> ['a','b','c'] when it has between n_min and n_max parts, else None."""
    parts = [p.strip() for p in (value or "").split("|")]
    return parts if n_min <= len(parts) <= n_max else None


def _words(text: str) -> int:
    return len(re.sub(r"==|\*\*", "", text or "").split())


def _is_picture_ref(ref: str) -> bool:
    return bool(ref)


def parse_studio_slide(lines: List[Tuple[int, str]], stype: str, slide_n: int, add_issue: Callable[..., None],
                       section_line: int, fallback_headline: str = "") -> Dict[str, Any]:
    """Read one studio slide. `lines` are (line number, text) pairs of the section; add_issue(sev, code, msg, line, field, hint)."""
    allowed = FIELDS[stype]
    vals: Dict[str, str] = {}
    rep: Dict[str, List[Tuple[int, str]]] = {k: [] for k in REPEATED}
    where: Dict[str, int] = {}
    for ln, raw in lines:
        if not raw.strip() or re.match(r"^\s*(---+|\*\*\*+|___+)\s*$", raw):
            continue
        m = _KEY.match(raw)
        key = _LOOKUP.get(re.sub(r"[_-]+", " ", m.group(1).strip().lower())) if m else None
        if not m or key is None:
            add_issue("WARN", "CONTENT_IGNORED", f"'{raw.strip()[:50]}' is not a {stype} field, so it is not shown.", ln, None,
                      f"A {stype} slide uses: {', '.join(sorted(allowed))}.")
            continue
        if key not in allowed:
            add_issue("WARN", "FIELD_NOT_USED", f"'{m.group(1)}:' is not used on a {stype} slide.", ln, key,
                      f"A {stype} slide uses: {', '.join(sorted(allowed))}.")
            continue
        if key in REPEATED:
            rep[key].append((ln, m.group(2)))
        else:
            if key in vals:
                add_issue("WARN", "FIELD_REPEATED", f"'{m.group(1)}:' appears twice; the last one is used.", ln, key)
            vals[key] = m.group(2)
            where[key] = ln
    s: Dict[str, Any] = {"type": stype}
    s["headline"] = vals.get("headline") or fallback_headline
    for k in ("series", "kicker", "body", "alt", "cta", "until", "legal", "ribbon", "author", "who", "save", "note"):
        if vals.get(k):
            s[k] = vals[k].strip()[:160]
    ref = vals.get("image", "").strip().strip("<>").strip("\"'")
    if ref:
        s["image"] = ref
    if vals.get("search"):
        s["image_search"] = vals["search"][:120]
    if "price" in vals:
        s["price"] = parse_price(vals["price"])
    if "sizes" in vals:
        s["sizes"] = parse_sizes(vals["sizes"])
    if "facts" in vals:
        s["facts"] = [f.strip() for f in re.split(r"\s*[|·;]\s*", vals["facts"]) if f.strip()][:6]
    if "bundle" in vals:
        s["bundle"] = parse_price(vals["bundle"])
    if "quote" in vals:
        s["quote"] = vals["quote"].strip().strip("\"“”")
    if "stars" in vals:
        try:
            s["stars"] = max(1, min(5, int(float(vals["stars"].strip().split("/")[0]))))
        except ValueError:
            add_issue("WARN", "FIELD_FORMAT", f"stars '{vals['stars']}' is not a number from 1 to 5.", where.get("stars", section_line), "stars")

    def bars(key: str, n_min: int, n_max: int, names: List[str]) -> List[Dict[str, str]]:
        out = []
        for ln, v in rep[key]:
            parts = split_bars(v, n_min, n_max)
            if parts is None:
                add_issue("ERROR", "FIELD_FORMAT", f"'{key}:' needs {' | '.join(names[:n_min])}"
                          + (f" (and optionally {' | '.join(names[n_min:n_max])})" if n_max > n_min else "") + f"; this has {len([p for p in v.split('|')])} part(s).",
                          ln, key, f"Write it as  {key}: {' | '.join(names[:n_max])}")
                continue
            parts += [""] * (len(names) - len(parts))
            out.append(dict(zip(names, parts)))
        return out

    if stype in ("collection", "gift", "byage"):
        s["opts"] = bars("item", 2, 4, ["pic", "name", "price", "note"])
        for it in s["opts"]:
            it["price"] = inr(it["price"])
    if stype == "tip":
        s["steps"] = bars("step", 2, 2, ["title", "text"])
    if stype == "details":
        tags = []
        for ln, v in rep["tag"]:
            parts = split_bars(v, 2, 3)
            pos = re.match(r"^\s*(-?[\d.]+)\s*%?\s*,\s*(-?[\d.]+)\s*%?\s*$", parts[0]) if parts else None
            if not parts or not pos:
                add_issue("ERROR", "FIELD_FORMAT", "'tag:' needs  x%,y% | name | price  (for example  62%,42% | Fuchsia frock | 1899).", ln, "tag")
                continue
            xy = [float(pos.group(1)), float(pos.group(2))]
            if any(c < 0 or c > 100 for c in xy):
                add_issue("WARN", "FIELD_RANGE", "A tag position should be between 0% and 100%; it was moved onto the picture.", ln, "tag")
            tags.append({"x": max(0.0, min(100.0, xy[0])), "y": max(0.0, min(100.0, xy[1])), "name": parts[1],
                         "price": inr(parts[2]) if len(parts) > 2 else ""})
        specs = bars("spec", 2, 2, ["value", "label"])
        s["tags"], s["specs"] = tags, specs
        if tags and specs:
            add_issue("ERROR", "FIELD_CONFLICT", "A details slide can have tags or specs, not both.", where.get("headline", section_line), "spec",
                      "Keep either the tag: lines or the spec: lines.")
        if len(tags) > 4:
            add_issue("ERROR", "TOO_MANY", "A details slide takes at most 4 tags.", section_line, "tag")
        if len(specs) > 4:
            add_issue("ERROR", "TOO_MANY", "A details slide takes at most 4 specs.", section_line, "spec")
        sw = []
        for ln, v in rep["swatch"]:
            parts = split_bars(v, 1, 2)
            hx = re.match(r"^#?([0-9A-Fa-f]{6})$", parts[0]) if parts else None
            if not hx:
                add_issue("WARN", "FIELD_FORMAT", "'swatch:' needs  #hex | name  (for example  #c81d63 | Fuchsia).", ln, "swatch")
                continue
            sw.append({"hex": "#" + hx.group(1), "name": parts[1] if len(parts) > 1 else ""})
        s["swatches"] = sw[:4]
    if stype == "byage":
        ages = [a.strip() for a in re.split(r"\s*,\s*", vals.get("ages", "")) if a.strip()] or list(DEFAULT_AGES)
        s["ages"] = ages
        s["age"] = vals.get("age", "").strip()
    if not s["headline"] and stype != "proof":
        add_issue("WARN", "NO_HEADLINE", f"The {stype} slide has no headline.", section_line, "headline")

    ln0 = where.get("headline", section_line)
    # ---- limits from the template table: the render would not fit more ----
    def too_long(field: str, text: str, max_words: int, line: int) -> None:
        if _words(text) > max_words:
            add_issue("ERROR", "TOO_LONG", f"The {field} is {_words(text)} words; a {stype} slide fits at most {max_words}.", line, field,
                      f"Shorten it to {max_words} words or fewer.")

    if stype == "hero":
        too_long("headline", s["headline"], 10, ln0)
        too_long("body", s.get("body", ""), 22, where.get("body", ln0))
        if len(s.get("facts", [])) > 3:
            add_issue("ERROR", "TOO_MANY", "A hero slide shows at most 3 facts.", where.get("facts", ln0), "facts")
    elif stype == "offer":
        if "price" not in vals or not s.get("price", {}).get("was"):
            add_issue("ERROR", "FIELD_FORMAT", "An offer slide needs  price: 699 -> 549  (old price, an arrow, the new price).",
                      where.get("price", section_line), "price")
        too_long("headline", s["headline"], 10, ln0)
    elif stype == "collection":
        if not 2 <= len(s["opts"]) <= 4:
            add_issue("ERROR", "ITEM_COUNT", f"A collection needs 2 to 4 item: lines; this has {len(s['opts'])}.", section_line, "item")
        too_long("headline", s["headline"], 12, ln0)
    elif stype == "gift":
        if len(s["opts"]) != 2:
            add_issue("ERROR", "ITEM_COUNT", f"A gift slide needs exactly 2 item: lines; this has {len(s['opts'])}.", section_line, "item")
        too_long("headline", s["headline"], 12, ln0)
    elif stype == "byage":
        if len(s["opts"]) != 3:
            add_issue("ERROR", "ITEM_COUNT", f"A byage slide needs exactly 3 item: lines; this has {len(s['opts'])}.", section_line, "item")
        norm = lambda a: re.sub(r"[\s–—-]+", "", a.lower())
        if not s["age"]:
            add_issue("ERROR", "MISSING_FIELD", "A byage slide needs  age: 6–12 months  (the box that lights up).", section_line, "age")
        else:
            match = next((a for a in s["ages"] if norm(a) == norm(s["age"])), None)
            if match is None:
                add_issue("ERROR", "FIELD_FORMAT", f"age '{s['age']}' is not one of the ages: {', '.join(s['ages'])}.",
                          where.get("age", section_line), "age", "Use one of the ages, or list your own with  ages: a, b, c.")
            else:
                s["age"] = match
        too_long("headline", s["headline"], 12, ln0)
    elif stype == "proof":
        too_long("quote", s.get("quote", ""), 25, where.get("quote", ln0))
        if not s.get("quote"):
            add_issue("ERROR", "MISSING_FIELD", "A proof slide needs a quote: line.", section_line, "quote")
    elif stype == "tip":
        if not 2 <= len(s["steps"]) <= 4:
            add_issue("ERROR", "ITEM_COUNT", f"A tip needs 2 to 4 step: lines; this has {len(s['steps'])}.", section_line, "step")
        for st in s["steps"]:
            if _words(st["text"]) > 14:
                add_issue("ERROR", "TOO_LONG", f"The step '{st['title']}' has {_words(st['text'])} words; at most 14 fit.", section_line, "step")
        too_long("headline", s["headline"], 14, ln0)
    elif stype == "details":
        too_long("headline", s["headline"], 12, ln0)
        if not s["tags"] and not s["specs"] and not s.get("image"):
            add_issue("WARN", "NO_DETAILS", "A details slide with no picture, tag: or spec: lines shows only its headline.", section_line)
    return s


def picture_refs(slide: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(where, reference) for every picture a studio slide names: ('image', ref) or ('item:2', ref)."""
    out: List[Tuple[str, str]] = []
    if slide.get("image"):
        out.append(("image", slide["image"]))
    for i, it in enumerate(slide.get("opts") or []):
        if it.get("pic"):
            out.append((f"item:{i}", it["pic"]))
    return out


def studio_fallback(slide: Dict[str, Any]) -> Dict[str, Any]:
    """The plain slide a studio slide becomes in another style: a point slide with its words (a `tip` keeps its steps
    as bullets), or an image slide when it has a picture."""
    t = slide.get("type")
    head = slide.get("headline") or slide.get("quote") or ""
    bullets: List[str] = []
    if t == "tip":
        bullets = [f"{st['title']}: {st['text']}" if st.get("text") else st["title"] for st in slide.get("steps", [])]
    elif slide.get("opts"):
        bullets = [" – ".join(x for x in (it.get("name"), it.get("price")) if x) for it in slide["opts"]]
    elif slide.get("specs"):
        bullets = [f"{sp['value']} {sp['label']}" for sp in slide["specs"]]
    body = slide.get("body") or slide.get("note") or ""
    if t == "proof":
        body = (slide.get("quote") or "") + (f" — {slide['author']}" if slide.get("author") else "")
        head = head or "What buyers say"
    pr = (slide.get("price") or {}).get("now")
    if pr and not body:
        body = pr
    out: Dict[str, Any] = {"type": "point", "headline": head, "body": body}
    if bullets:
        out["bullets"] = bullets[:4]
    pic = slide.get("image") or next((it["pic"] for it in slide.get("opts", []) if it.get("pic")), "")
    if pic:
        out = {"type": "image", "headline": head, "body": body, "image": pic, "image_fit": "cover"}
        if bullets:
            out["bullets"] = bullets[:3]
        if slide.get("alt"):
            out["alt"] = slide["alt"]
    if not out.get("body") and not out.get("bullets") and out["type"] == "point":
        out["body"] = out["headline"]
    return out
