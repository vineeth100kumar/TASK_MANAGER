"""brain_notice.py - the brain's first job: one short spoken line that says who a notification is from.

Used through brain.run_now only (Speaker._notice). The prompt gets the kind, the sender's name and what to
call the person, never the notification text. The caller may pass the text's words as the private
facts["_body_words"] (a set of lowercase words); they are used by check() only, never put in a prompt.
Anything that fails the check falls back to speaker.notice_line, the local templates.
"""

from __future__ import annotations

import re

import brain

MAX_LINE = 90

# {"line": "<1-90 characters, no quote, backslash or control character>"}
GRAMMAR = r'''root ::= "{\"line\": \"" char{1,90} "\"}"
char ::= [^"\\\x00-\x1f]
'''

_PERSONA = ("You are Sage's voice, a dry, loyal butler-AI in the manner of Alfred Pennyworth and Jarvis. "
            "Plain spoken English, no emojis, no exclamation marks, no stock phrases. ")


# Memory context kept short: the 3 s answer budget and llama ctx 512 (SAGE_LLM_CTX) leave little room.
CONTEXT_MAX = 300


def _clean(s: object, n: int = 60) -> str:
    return re.sub(r"[\x00-\x1f\"\\{}]", " ", str(s or "")).strip()[:n]


def prompt(facts: dict, context: str = "") -> str:
    """Only kind, who, callMe and the memory context; keys starting with "_" (the private body words) are never read."""
    kind, who, call_me = _clean(facts.get("kind")), _clean(facts.get("who")), _clean(facts.get("callMe"))
    return (_PERSONA + f"A {kind or 'message'} notification has arrived from {who or 'someone'}. "
            f"Say ONE short spoken line (under 15 words) telling {call_me or 'sir'} who it is from. "
            + (f"What you know about the user: {_clean(context, CONTEXT_MAX)} " if _clean(context, CONTEXT_MAX) else "")
            + "Say who it is from and never what it says. Reply as JSON: {\"line\": \"...\"}")


def check(facts: dict, out: dict) -> tuple:
    line = str(out.get("line", ""))
    who = str(facts.get("who") or "").strip()
    if not line.strip() or len(line) > MAX_LINE:
        return False, "length"
    if who and who.lower() not in line.lower():
        return False, "no_sender"
    rest = re.sub(re.escape(who), " ", line, flags=re.I) if who else line
    if any(c.isdigit() for c in rest):
        return False, "digits"
    body = {w.lower() for w in (facts.get("_body_words") or ())}
    if body and any(w in body for w in re.findall(r"[^\W\d_]{4,}", rest.lower())):
        return False, "body_word"
    return True, ""


def body_words(text: str) -> set:
    """Lowercase words of 4+ letters, for check() only."""
    return {w.lower() for w in re.findall(r"[^\W\d_]{4,}", text or "")}


def _noop(facts: dict, out: dict = None) -> None:
    return None


brain.JOBS["notice"] = brain.Job(prompt=prompt, grammar=GRAMMAR, keys=("line",), n_predict=48, timeout_s=3.0,
                                 check=check, apply=_noop, fallback=_noop)
