"""Sage Talk: answer a general-knowledge question ("what is an astronaut") with Groq.

Privacy: only the user's question LINE (text, capped at 200 characters) is sent. Never audio
(speech to text stays on the Pi), never a task, note, reminder or any saved record. A line
that mentions the user's own data is never a question for Groq; the rules keep it.
SAGE_TALK_ASK=0 turns this off. No key, an error or a timeout gives a friendly line and
nothing else changes. At most MAX_PER_HOUR asks an hour protect the quota.
"""
import os
import re
import threading
import time
from collections import deque
from typing import Deque, Tuple

import canvas_thinker

MAX_QUESTION = 200
MAX_PER_HOUR = 20
TIMEOUT_S = 8
MAX_TOKENS = 120
FAILED = "I couldn't look that up right now."
BUSY = "I've looked up a lot this hour. Try again a little later."
SYSTEM = ("Answer the question in at most 2 short plain spoken sentences. No markdown, no lists, "
          "no preamble. If you are not sure, say so briefly.")

_KNOWLEDGE = re.compile(
    r"^(?:(?:please|hey sage|tell me|can you tell me|do you know)\s+)*"
    r"(?:what is|what's|what are|what was|who is|who was|who are|how many|how much|how far|"
    r"when did|where is|why is|why do|define|calculate)\b", re.I)
_MATH = re.compile(r"^[\d\s.,+\-*/x×÷()%^=]+$|^\d[\d.,]*\s*(?:plus|minus|times|divided by|multiplied by|over|to the power of)\s*\d", re.I)
# the user's own data, the app's own words, and things only the phone or Pi knows
_PERSONAL = re.compile(
    r"\b(?:my|me|mine|i|i'm|i've|i'd|we|our|tasks?|reminders?|alarms?|timers?|events?|today|tomorrow|tonight|"
    r"yesterday|inbox|overdue|schedule|calendar|habits?|notes?|playing|song|volume|next|left|remaining|due|"
    r"time|date|weather|day)\b", re.I)

_calls: Deque[float] = deque()
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("SAGE_TALK_ASK", "1").strip().lower() not in ("0", "off", "false", "no")


def is_question(text: str) -> bool:
    """A clear general-knowledge line that says nothing about the user's own data."""
    if not enabled():
        return False
    line = re.sub(r"\s+", " ", (text or "").strip().rstrip("?.! "))
    if not line or _PERSONAL.search(line):
        return False
    return bool(_KNOWLEDGE.match(line) or (re.search(r"\d", line) and _MATH.match(line)))


_DEFINE = re.compile(
    r"^(?:(?:please|hey sage|tell me|can you tell me|do you know)\s+)*"
    r"(?:what is|what's|what are|define|explain)\s+(?:the (?:meaning|definition) of\s+)?(?:an?|the)\s+\w", re.I)
# own-data words without the app's nouns: "a task manager" is a general question, "my tasks" is not
_OWN = re.compile(r"\b(?:my|me|mine|i|i'm|i've|i'd|we|our|today|tomorrow|tonight|yesterday|overdue|due|left|"
                  r"remaining|next|playing|volume|time|date|weather|day|song)\b", re.I)


def is_definition(text: str) -> bool:
    """"what is a task manager", "define an alarm": general, even with an app word in it."""
    if not enabled():
        return False
    line = re.sub(r"\s+", " ", (text or "").strip().rstrip("?.! "))
    return bool(line and _DEFINE.match(line) and not _OWN.search(line))


def _allowed() -> bool:
    now = time.time()
    with _lock:
        while _calls and _calls[0] <= now - 3600:
            _calls.popleft()
        if len(_calls) >= MAX_PER_HOUR:
            return False
        _calls.append(now)
        return True


def _plain(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()[:400]


def _groq(question: str, system: str = SYSTEM) -> str:
    import httpx
    model = os.getenv("SAGE_CHAT_GROQ_MODEL", "").strip() or canvas_thinker._setting("GROQ_LLM_MODEL") or canvas_thinker.GROQ_DEFAULT_MODEL
    res = httpx.post(
        canvas_thinker.GROQ_URL,
        headers={"Authorization": f"Bearer {canvas_thinker.groq_key()}"},
        json={"model": model, "temperature": 0.2, "max_tokens": MAX_TOKENS,
              "messages": [{"role": "system", "content": system}, {"role": "user", "content": question}]},
        timeout=TIMEOUT_S,
    )
    if res.status_code != 200:
        raise RuntimeError(f"Groq said {res.status_code}")
    return res.json()["choices"][0]["message"].get("content") or ""


def answer(question: str) -> Tuple[bool, str]:
    """(ok, text). Blocking: call it from a worker thread. Never raises."""
    question = re.sub(r"\s+", " ", (question or "").strip())[:MAX_QUESTION]
    if not enabled() or not question or not canvas_thinker.groq_key():
        return False, FAILED
    if not _allowed():
        return False, BUSY
    try:
        text = _plain(_groq(question))
    except Exception as e:
        print(f"Talk ask: Groq failed: {type(e).__name__}")
        return False, FAILED
    return (True, text) if text else (False, FAILED)
