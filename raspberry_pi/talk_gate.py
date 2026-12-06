"""talk_gate.py - Sage Talk's three tiny questions for the small model on the Pi (llama_helper).

The model never writes a title, date or time. It only picks among answers the rules already made:
  confirm_intent  yes / no          "Rules read this as a reminder. Is that right?"
  pick_one        0..N              which of the rules' candidate tasks (0 = none)
  am_pm           am / pm           a bare hour with no clue in the words
The output is limited by a llama.cpp grammar, temperature 0, 4 tokens. An answer counts only when
its probability is at least 0.8; anything else (low odds, timeout, server not ready, off) is None,
which means "unsure": Talk keeps the rules' answer and shows its normal card.
Not the old `ask` hook of voice_command: that one wants a whole JSON command back.
"""

from __future__ import annotations

import math
from typing import List, Optional

import llama_helper

MIN_PROB = 0.8
N_PREDICT = 4
MAX_TEXT = 100       # characters of the transcript in the prompt (the whole prompt stays under 100 tokens)
MAX_LABEL = 40

_INTENT_WORDS = {"add": "a new task", "remind": "a reminder", "event": "a calendar event", "note": "a note",
                 "habit": "a habit", "complete": "marking a task done", "snooze": "snoozing a task",
                 "move": "moving a task to another time"}


def available() -> bool:
    return llama_helper.enabled()


def _chat(question: str) -> str:
    return ("<|start_header_id|>user<|end_header_id|>\n\n" + question +
            "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n")


def _heard(text: str) -> str:
    return " ".join((text or "").replace('"', "'").split())[:MAX_TEXT]


def _probability(out: dict) -> Optional[float]:
    """Chance of the first token the model chose (llama-server gives logprob or prob, by version)."""
    try:
        first = (out.get("completion_probabilities") or [])[0]
        if "logprob" in first:
            return math.exp(float(first["logprob"]))
        if "prob" in first:
            return float(first["prob"])
        chosen = str(first.get("tok_str") or first.get("token") or first.get("content") or "")
        for entry in first.get("probs") or first.get("top_logprobs") or []:
            if str(entry.get("tok_str") or entry.get("token") or "") == chosen:
                return float(entry["prob"]) if "prob" in entry else math.exp(float(entry["logprob"]))
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return None


def _ask(question: str, grammar: str) -> Optional[str]:
    """The model's one-word answer, or None when it is unsure or unavailable."""
    out = llama_helper.ask({"prompt": _chat(question), "grammar": grammar, "n_predict": N_PREDICT, "temperature": 0,
                            "n_probs": 5, "cache_prompt": True, "stream": False})
    if not out:
        return None
    p = _probability(out)
    if p is None or p < MIN_PROB:
        return None
    return str(out.get("content") or "").strip().lower() or None


def confirm_intent(text: str, intent: str) -> Optional[bool]:
    what = _INTENT_WORDS.get(intent, "a task")
    answer = _ask(f'Voice note: "{_heard(text)}"\nA rule engine read it as {what}. Is that right? Answer yes or no.',
                  'root ::= "yes" | "no"')
    return {"yes": True, "no": False}.get(answer or "")


def pick_one(text: str, labels: List[str]) -> Optional[int]:
    """1..len(labels) for a candidate, 0 for none of them, None when unsure."""
    if not 2 <= len(labels) <= 9:
        return None
    lines = "\n".join(f"{n}. {l[:MAX_LABEL]}" for n, l in enumerate(labels, 1))
    answer = _ask(f'Voice note: "{_heard(text)}"\nWhich task does it mean?\n{lines}\n0. none of them\nAnswer with the number.',
                  f"root ::= [0-{len(labels)}]")
    return int(answer) if answer and answer.isdigit() and int(answer) <= len(labels) else None


def am_pm(text: str, hhmm: str) -> Optional[str]:
    answer = _ask(f'Voice note: "{_heard(text)}"\nThe time said is {int(hhmm[:2])}:{hhmm[3:]} with no am or pm. Is it am or pm? Answer am or pm.',
                  'root ::= "am" | "pm"')
    return answer if answer in ("am", "pm") else None
