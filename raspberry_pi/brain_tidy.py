"""brain_tidy.py - the brain's tidy job: a rushed to-do title ("call mtng abt grcy") becomes a clear short one.

Runs in the background after a new work item is saved (maybe_submit, called from the save paths; it never
waits). Only the title changes, and only if the user has not edited it meanwhile; the original is kept in
titleOriginal so POST /api/items/{id}/untidy can put it back. Hidden items, milestones and items from
Claude are never sent to the model. Nothing here runs unless SAGE_BRAIN is on.
"""

from __future__ import annotations

import math
import re

import brain

MAX_TITLE = 80
SOURCE = "brain"

# {"title": "<1-80 characters, no quote, backslash or control character>"}
GRAMMAR = r'''root ::= "{\"title\": \"" char{1,80} "\"}"
char ::= [^"\\\x00-\x1f]
'''

_SHORTHAND = {"w/", "w/o", "tmrw", "tmr", "tmw", "pls", "plz", "abt", "msg", "b4", "thx", "rmnd", "appt", "mtg"}
_VOWELS = set("aeiou")


def looks_rushed(title: object) -> bool:
    """Pure rule: 1-5 words, and all lowercase, or a vowel-less word of 3+ letters, or common shorthand."""
    words = str(title or "").split()
    if not 1 <= len(words) <= 5:
        return False
    low = [w.lower().strip(".,;:!?()\"'") for w in words]
    if any(w in _SHORTHAND for w in low):
        return True
    # A 3-letter word with y ("gym", "try", "why") is a real word; "grcy" and "mtg" are shorthand.
    if any(len(w) >= 3 and w.isalpha() and not (set(w) & _VOWELS) and (len(w) >= 4 or "y" not in w) for w in low):
        return True
    text = " ".join(words)
    return any(c.isalpha() for c in text) and text == text.lower()


def eligible(item: dict) -> bool:
    """Never hidden items, milestones or items from Claude; the title must look rushed."""
    if not isinstance(item, dict) or item.get("isHidden"):
        return False
    if item.get("entityType") == "milestone" or item.get("type") == "milestone":
        return False
    if str(item.get("source") or "").lower() == "claude" or item.get("titleOriginal"):
        return False
    return bool(item.get("id")) and looks_rushed(item.get("title"))


def maybe_submit(item: dict) -> bool:
    """Queue a tidy for a freshly saved item. Non-blocking; does nothing when the brain is off."""
    try:
        if not brain.enabled() or not eligible(item):
            return False
        brain.submit(brain.JOBS["tidy"], {"id": item["id"], "title": str(item["title"])})
        return True
    except Exception as e:
        print(f"brain: tidy submit failed {e}", flush=True)
        return False


def _clean(s: object, n: int = 120) -> str:
    return re.sub(r"[\x00-\x1f\"\\{}]", " ", str(s or "")).strip()[:n]


def prompt(facts: dict, context: str = "") -> str:
    know = f"What you know about the user: {_clean(context, 300)}\n" if _clean(context, 300) else ""
    return (know + "Rewrite a hurried to-do title into a clear short title, in the same language. "
            "Keep every name and number exactly. Add nothing new. "
            f"Title: {_clean(facts.get('title'))}\nReply as JSON: {{\"title\": \"...\"}}")


def check(facts: dict, out: dict) -> tuple:
    old, new = str(facts.get("title") or "").strip(), str(out.get("title", "")).strip()
    if not new or new == old or len(new) > MAX_TITLE:
        return False, "title"
    old_nums, new_nums = re.findall(r"\d+", old), re.findall(r"\d+", new)
    if any(n not in new_nums for n in old_nums) or any(n not in old_nums for n in new_nums):
        return False, "digits"
    new_words = re.findall(r"\w+", new)
    for w in re.findall(r"\b[A-Z]\w*", old):
        if w not in new_words:
            return False, "name"
    starts = {w[0].lower() for w in new_words}
    firsts = [w[0].lower() for w in re.findall(r"\w+", old) if w[0].isalpha()]
    if firsts and sum(1 for c in firsts if c in starts) < math.ceil(len(firsts) / 2):
        return False, "unrelated"
    return True, ""


_announce = None  # (loop, broadcast) from db_server at startup, so open pages refresh like other Pi writes


def attach(loop, broadcast) -> None:
    global _announce
    _announce = (loop, broadcast)


class _Skip(Exception):
    pass


def apply(facts: dict, out: dict) -> None:
    """Re-read the item and change only its title, only if it is still the original text."""
    import item_actions

    new = str(out["title"]).strip()
    old = str(facts.get("title") or "")

    def change(item: dict) -> None:
        if item.get("title") != old or item.get("titleOriginal") or not eligible({**item, "title": old}):
            raise _Skip()
        item["titleOriginal"] = old
        item["title"] = new

    try:
        saved = item_actions.update_item(facts["id"], change, SOURCE, "brain-tidy")
    except _Skip:
        print("brain: tidy skipped, item changed", flush=True)
        return
    if saved and _announce:
        import asyncio
        loop, broadcast = _announce
        asyncio.run_coroutine_threadsafe(broadcast(item_actions.change_event(saved[1], facts["id"], SOURCE)), loop)


def untidy(item: dict) -> None:
    """Put titleOriginal back as the title and drop it (item_actions change function)."""
    original = item.pop("titleOriginal", None)
    if original:
        item["title"] = original


def _noop(facts: dict, out: dict = None) -> None:
    return None


brain.JOBS["tidy"] = brain.Job(prompt=prompt, grammar=GRAMMAR, keys=("title",), n_predict=32, timeout_s=20.0,
                               check=check, apply=apply, fallback=_noop)
