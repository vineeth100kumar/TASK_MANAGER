"""brain_worth.py - the brain's job for grey-zone notifications: is this worth saying out loud?

Used through brain.run_now only (Speaker._announce_if_worth), and only for whatsapp/email/message
notices that every code rule has already decided to speak. The model can only turn "say" into "stay
quiet", never the reverse; calls never come here. The prompt gets kind, sender, sender rank, local
time, home/away and work/chill mode, never the notification text. The answer counts only when the
probability of the yes/no word is at least 0.8 (read from llama's raw token probabilities); under that,
a timeout, brain off or any failure, the notice is said as before.
"""

from __future__ import annotations

import math
import re

import brain

MIN_PROB = 0.8
CONTEXT_MAX = 300

# {"say": "yes"} or {"say": "no"}
GRAMMAR = r'''root ::= "{\"say\": \"" ("yes" | "no") "\"}"
'''


def _clean(s: object, n: int = 60) -> str:
    return re.sub(r"[\x00-\x1f\"\\{}]", " ", str(s or "")).strip()[:n]


def prompt(facts: dict, context: str = "") -> str:
    """Only kind, who, rank, time, where, mode and the memory context; "_" keys are never read."""
    ctx = _clean(context, CONTEXT_MAX)
    return (f"A {_clean(facts.get('kind')) or 'message'} notification arrived from {_clean(facts.get('who')) or 'someone'} "
            f"({_clean(facts.get('rank')) or 'new'} sender) at {_clean(facts.get('time'))}. "
            f"The user is {_clean(facts.get('where')) or 'home'}"
            + (f" in {_clean(facts.get('mode'))} mode" if _clean(facts.get('mode')) else "") + ". "
            + (f"What you know about the user: {ctx} " if ctx else "")
            + "Should a home assistant interrupt the user to announce this? Say no only for low-value "
              "interruptions. Reply as JSON: {\"say\": \"yes\"} or {\"say\": \"no\"}")


def _probability(facts: dict, word: str):
    """Chance of the yes/no word itself: the raw logprob of the token that spells it, None if not found."""
    try:
        for t in facts.get("_probs") or []:
            if str(t.get("token", "")).strip().strip('"').lower() == word:
                return math.exp(float(t["logprob"]))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


def check(facts: dict, out: dict) -> tuple:
    word = out.get("say")
    if word not in ("yes", "no"):
        return False, "answer"
    p = _probability(facts, word)
    if p is None or p < MIN_PROB:
        return False, "low_confidence"
    return True, ""


def _noop(facts: dict, out: dict = None) -> None:
    return None


brain.JOBS["worth"] = brain.Job(prompt=prompt, grammar=GRAMMAR, keys=("say",), n_predict=8, timeout_s=2.0,
                                check=check, apply=_noop, fallback=_noop, n_probs=5)
