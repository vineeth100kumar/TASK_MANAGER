"""Sage Talk: understand any wording, and chat. Two small helpers for talk_api.understand.

1. read(text): when the rules are unsure, the on-Pi model (llama_helper, never a cloud AI) reads the
   intent as JSON {"intent", "what", "when"} under a grammar. Guard: the intent is on an allow-list and
   every word of `what` / `when` is a word the user said (nothing invented), else "unknown". The caller
   rebuilds a canonical sentence and runs it through the normal rules, so every change still gets its
   usual card. Off, slow (2.5 s) or invalid gives None, which means the old behaviour.
2. Chit-chat: greeting(text) is a local regex (no model). reply(text, greeting) answers in a line or two:
   Groq gets ONLY that line (text, <= 200 chars) plus the name to address, and only when the local
   greeting regex matched it; a line the model called "chat" gets a template and never leaves the Pi.
SAGE_TALK_CHAT=0 turns all of it off.
"""
import json
import os
import re
import time
from typing import Optional, Tuple

import llama_helper
import logstore

TIMEOUT_S = 2.5
ROUTE_TIMEOUT_S = 5.0     # all of route()'s questions together: the model understands every line, so it gets room (the logs show each time)
WAIT_FOR_LOAD_S = 8.0     # a model still loading (the Talk page wakes it on each mic tap) gets this long
MAX_LINE = 200
INTENTS = ("add", "remind", "event", "complete", "move", "snooze", "query", "chat", "unknown")
UNSURE_SAY = "Sorry, I didn't get that. Could you say it another way?"

GRAMMAR = r'''root ::= "{" ws "\"intent\":" ws intent "," ws "\"what\":" ws s80 "," ws "\"when\":" ws s40 ws "}"
ws ::= [ ]?
intent ::= "\"" ("add" | "remind" | "event" | "complete" | "move" | "snooze" | "query" | "chat" | "unknown") "\""
s80 ::= "\"" [^"\\\n]{0,80} "\""
s40 ::= "\"" [^"\\\n]{0,40} "\""
'''

_SHOTS = (
    ("don't let me forget to call mom at 6", "remind", "call mom", "at 6"),
    ("I need milk", "add", "milk", ""),
    ("put dentist on friday 4pm", "event", "dentist", "friday 4pm"),
    ("I finished the report", "complete", "report", ""),
    ("push the gym to tomorrow", "move", "gym", "tomorrow"),
    ("remind me later about the taxes", "snooze", "taxes", ""),
    ("what's on today", "query", "", "today"),
    ("hey", "chat", "", ""),
    ("how are you", "chat", "", ""),
    ("thanks a lot", "chat", "", ""),
    ("purple monkey dishwasher", "unknown", "", ""),
)
_STOP = set("a an the to my me i of for on at and in it that this is am are was be do did so just please about by with".split())
_ADDISH = re.compile(r"\b(?:add|remind|reminder|create|new|task|to-?do|note|schedule|book|set)\b", re.I)

_GREET = [
    ("greet", re.compile(r"(?:hi|hello|hey|hiya|yo|howdy|hi there|hello there|hey there)(?:\s+sage)?", re.I)),
    ("morning", re.compile(r"good\s+(?:afternoon|evening)(?:\s+sage)?", re.I)),
    ("night", re.compile(r"(?:good\s*night|night night|nighty night|sleep well)(?:\s+sage)?", re.I)),
    ("thanks", re.compile(r"(?:(?:thanks|thank you|thankyou|cheers)(?:\s+(?:a lot|so much|very much|sage|mate))*|much appreciated|appreciate it)", re.I)),
    ("how", re.compile(r"(?:hey\s+)?(?:sage\s+)?(?:how are you|how are you doing|how's it going|how is it going|how do you do|what's up|whats up|sup)(?:\s+(?:today|sage))?", re.I)),
    ("who", re.compile(r"(?:who|what) are you|what's your name|what is your name|who is this", re.I)),
    ("bye", re.compile(r"(?:bye|goodbye|see you|see you later|talk to you later|later)(?:\s+sage)?", re.I)),
]


def enabled() -> bool:
    return os.environ.get("SAGE_TALK_CHAT", "1").strip() != "0"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[.!?,]+", " ", text or "")).strip()


def greeting(text: str) -> Optional[str]:
    """greet, morning, night, thanks, how, who or bye for an obvious chit-chat line; no model."""
    if not enabled():
        return None
    line = _clean(text)
    for kind, rx in _GREET:
        if rx.fullmatch(line):
            return kind
    parts = [_clean(p) for p in re.split(r"[.!?,]+", text or "") if _clean(p)]
    if len(parts) > 1:                      # "Hello. Hi." : every piece is chit-chat
        kinds = [next((k for k, rx in _GREET if rx.fullmatch(p)), None) for p in parts]
        if all(kinds):
            return kinds[0]
    return None


def unsure(text: str, cmd) -> bool:
    """The rules did not really understand: low confidence, or a bare 'add' with no add/remind word."""
    import voice_command as vc
    if not enabled() or not llama_helper.talk_enabled() or cmd.intent == "query":
        return False
    return cmd.confidence < vc.LOW_CONFIDENCE or (cmd.intent == "add" and not _ADDISH.search(text))


def chatty(title: str) -> bool:
    """A saved title that is a sentence ("I need milk"), not a thing: the model's `what` is cleaner."""
    return bool(re.match(r"(?:i|we)\b|.*\b(?:need|want|gotta|have to|got to)\b", title or "", re.I))


def _chat(text: str) -> str:
    shots = "\n".join(f'"{t}" -> {json.dumps({"intent": i, "what": w, "when": n})}' for t, i, w, n in _SHOTS)
    return ("<|start_header_id|>user<|end_header_id|>\n\n"
            "Read what the person said. intent is add, remind, event, complete, move, snooze, query (asks what is on), "
            "chat (small talk) or unknown. what and when use ONLY words they said.\n" + shots +
            f'\n"{" ".join(text.replace(chr(34), chr(39)).split())[:MAX_LINE]}" ->'
            "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n")


def _words(s: str) -> list:
    return re.findall(r"[a-z0-9']+", (s or "").lower())


def _from_text(field: str, said: set) -> bool:
    """Every word (not a stopword) of `field` was said; '6pm' counts when '6' was."""
    for w in _words(field):
        if w in _STOP or w in said:
            continue
        m = re.fullmatch(r"(\d{1,2}(?::\d\d)?)(am|pm)", w)
        if m and m.group(1) in said:
            continue
        return False
    return True


def check(text: str, parsed) -> Optional[dict]:
    """The guard: a dict {intent, what, when} that is safe to use, or None."""
    if not isinstance(parsed, dict) or set(parsed) != {"intent", "what", "when"}:
        return None
    intent, what, when = parsed["intent"], parsed["what"], parsed["when"]
    if intent not in INTENTS or not isinstance(what, str) or not isinstance(when, str):
        return None
    if intent in ("chat", "unknown"):
        return {"intent": intent, "what": "", "when": ""}
    said = set(_words(text))
    if not _from_text(what, said) or not _from_text(when, said):
        return None                                           # invented content
    what, when = " ".join(what.split()), " ".join(when.split())
    if intent in ("add", "remind", "event", "complete", "move", "snooze") and not [w for w in _words(what) if w not in _STOP]:
        return None
    if intent == "move" and not when:
        return None
    return {"intent": intent, "what": what, "when": when}


def read(text: str) -> Optional[dict]:
    """{intent, what, when} from the local model, or None (off, slow, invalid, unknown)."""
    if not enabled() or not llama_helper.talk_enabled():
        return None
    line = (text or "").strip()
    if not line or len(line) > MAX_LINE:
        return None
    try:
        out = llama_helper.ask({"prompt": _chat(line), "grammar": GRAMMAR, "n_predict": 70, "temperature": 0,
                                "cache_prompt": True, "stream": False}, timeout=TIMEOUT_S)
        parsed = json.loads(str((out or {}).get("content") or ""))
    except (TypeError, ValueError, AttributeError):
        return None
    got = check(line, parsed)
    return got if got and got["intent"] != "unknown" else None


# --- AI-first routing: the model decides command / my_data / general / chat before any rule ---

ROUTES = ("command", "my_data", "general", "chat", "clarify", "unknown")
ASK_MAX = 80
ROUTE_INTENTS = ("add", "remind", "event", "complete", "move", "snooze", "device", "none")
# The model answers small questions about the line, one at a time: what kind of thing it is, then its title,
# then its day and time (and a short question back when it can't tell). The code checks each answer and saves.
# All questions share one prompt up to the line, so llama-server reads that part once (cache_prompt) and each
# question costs only its own few words plus a few-word answer.
KINDS = {"task": ("command", "add"), "reminder": ("command", "remind"), "event": ("command", "event"),
         "done": ("command", "complete"), "move": ("command", "move"), "snooze": ("command", "snooze"),
         "device": ("command", "device"), "my_data": ("my_data", "none"), "general": ("general", "none"),
         "chat": ("chat", "none"), "unclear": ("clarify", "none"), "unknown": ("unknown", "none")}
QUESTIONS = {"kind": "What kind is it?", "title": "What is its title?", "when": "When?", "ask": "What should I ask them?"}
_GRAMMARS = {"kind": "root ::= " + " | ".join(f'"{k}"' for k in KINDS), "title": "root ::= [^\\n]{1,80}",
             "when": "root ::= [^\\n]{0,40}", "ask": "root ::= [^\\n]{1,80}"}
_N_PREDICT = {"kind": 4, "title": 24, "when": 14, "ask": 24}
# (line, kind, title, when)
_ROUTE_SHOTS = (
    ("what is the meaning of a task manager", "general", "", ""),
    ("what tasks do I have", "my_data", "", ""),
    ("is there anything on friday", "my_data", "", "friday"),
    ("explain how reminders work", "general", "", ""),
    ("I should probably call the bank tomorrow", "reminder", "call the bank", "tomorrow"),
    ("ugh I forgot to buy eggs", "task", "buy eggs", ""),
    ("how tall is everest", "general", "", ""),
    ("hey what's up", "chat", "", ""),
    ("thanks man", "chat", "", ""),
    ("am I busy tonight", "my_data", "", "tonight"),
    ("set an alarm for 7", "device", "", ""),
    ("play some arijit singh", "device", "", ""),
    ("turn the volume down a bit", "device", "", ""),
    ("shh someone's here", "device", "", ""),
    ("push the gym to tomorrow", "move", "gym", "tomorrow"),
    ("I finished the report", "done", "report", ""),
    ("put dentist on friday 4pm", "event", "dentist", "friday 4pm"),
    ("remind me that I have a concert on 14th of March", "reminder", "concert", "14th of March"),
    ("we've got a team dinner on saturday", "event", "team dinner", "saturday"),
    ("don't let me forget the electricity bill is due on the 20th", "reminder", "electricity bill due", "on the 20th"),
    ("I've got a flight to delhi on 20th december", "task", "flight to delhi", "20th december"),
    ("remind me to turn off the lights in 20 minutes", "reminder", "turn off the lights", "in 20 minutes"),
    ("purple monkey dishwasher", "unknown", "", ""),
)
# (line, ask): kind unclear, the model asks one short question back
_CLARIFY_SHOTS = (
    ("remind me about the thing", "What should I remind you about?"),
    ("move it", "Move which task, and to when?"),
    ("book it for 3", "3 in the morning or afternoon?"),
    ("call", "Who should I remind you to call?"),
    ("remind me at 3 to take the pills", "3 in the morning or afternoon?"),
)


def ai_first_enabled() -> bool:
    return enabled() and os.environ.get("SAGE_TALK_AI_FIRST", "1").strip().lower() not in ("0", "off", "false", "no")


def _route_prompt(text: str, question: str = "kind") -> str:
    shots = "\n".join(f'"{t}" -> kind: {k}' + (f"; title: {w}" if w else "") + (f"; when: {n}" if n else "") for t, k, w, n in _ROUTE_SHOTS)
    shots += "\n" + "\n".join(f'"{t}" -> kind: unclear; ask: {a}' for t, a in _CLARIFY_SHOTS)
    line = " ".join(text.replace(chr(34), chr(39)).split())[:MAX_LINE]
    return ("<|start_header_id|>user<|end_header_id|>\n\n"
            "Read what the person said and answer one question about it.\n"
            "kind: task (something to do), reminder (they want to be reminded), event (something at a set day or time), "
            "done (they finished one of their tasks), move (change a task's day or time), snooze (put a task off a little), "
            "device (alarm, timer, music, volume, lights, quiet), my_data (they ask about their own tasks, day or schedule), "
            "general (a knowledge question), chat (small talk), unclear (you can't tell what they mean) or unknown.\n"
            "title: the thing itself, short, in their words, without filler like I have, that, there's, remind me or the day.\n"
            "when: the day and time words they said, or nothing.\n"
            "ask: for unclear, one short question back.\n" + shots +
            f'\n\nThey said: "{line}"\n'
            f"{QUESTIONS[question]}"
            "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n")


def check_route(text: str, parsed) -> Optional[dict]:
    """Guard for route(): a dict {route, intent, what, when} or None. A command's words must have been said."""
    if not isinstance(parsed, dict) or set(parsed) not in ({"route", "intent", "what", "when"}, {"route", "intent", "what", "when", "ask"}):
        return None
    route, intent, what, when, ask = parsed["route"], parsed["intent"], parsed["what"], parsed["when"], parsed.get("ask", "")
    if route not in ROUTES or intent not in ROUTE_INTENTS or not isinstance(what, str) or not isinstance(when, str) or not isinstance(ask, str):
        return None
    if route == "clarify":      # a short question, or nothing: an odd question is treated as unknown
        ask = " ".join(ask.split())
        return {"route": route, "intent": "none", "what": "", "when": "", "ask": ask} if ask.endswith("?") and len(ask) <= ASK_MAX else None
    said = set(_words(text))
    if route == "command" and intent in ("add", "remind", "event", "complete", "move", "snooze"):
        got = check(text, {"intent": intent, "what": what, "when": when})
        return {"route": route, **got} if got else {"route": route, "intent": "none", "what": "", "when": ""}
    if route == "my_data":
        return {"route": route, "intent": "none", "what": "", "when": " ".join(when.split()) if _from_text(when, said) else ""}
    return {"route": route, "intent": intent if route == "command" else "none", "what": "", "when": ""}


def _ask_one(line: str, question: str, deadline: float) -> Optional[str]:
    """One question about the line; None when there is no time left or no answer."""
    left = deadline - time.monotonic()
    if left <= 0.05:
        return None
    out = llama_helper.ask({"prompt": _route_prompt(line, question), "grammar": _GRAMMARS[question],
                            "n_predict": _N_PREDICT[question], "temperature": 0, "cache_prompt": True, "stream": False}, timeout=left)
    content = (out or {}).get("content") if isinstance(out, dict) else None
    if content is None:
        return None
    answer = re.sub(rf"^{question}\s*:\s*", "", " ".join(str(content).split()), flags=re.I)   # "title: concert" -> "concert"
    return "" if answer.lower().strip(".") in _NOTHING else answer


_NOTHING = {"nothing", "none", "no", "n/a", "-"}


def _questions(line: str, deadline: float) -> Optional[dict]:
    """Ask kind, then what that kind needs. {route, intent, what, when, ask} or None when an answer is missing."""
    kind = _ask_one(line, "kind", deadline)
    if kind not in KINDS:
        return None
    route_, intent = KINDS[kind]
    got = {"route": route_, "intent": intent, "what": "", "when": "", "ask": ""}
    needs = {"add": ("title", "when"), "remind": ("title", "when"), "event": ("title", "when"), "move": ("title", "when"),
             "complete": ("title",), "snooze": ("title",)}.get(intent, ())
    needs += ("when",) if route_ == "my_data" else ("ask",) if route_ == "clarify" else ()
    for q in needs:
        answer = _ask_one(line, q, deadline)
        if answer is None:
            return None
        got["what" if q == "title" else q] = answer
    return got


def route(text: str) -> Optional[dict]:
    """{route, intent, what, when} from the local model, or None (off, not ready, slow, invalid, unknown).
    When the model is not ready it is started in the background and the caller uses the rules this turn."""
    if not ai_first_enabled() or not llama_helper.talk_enabled():
        return None
    line = (text or "").strip()
    if not line or len(line) > MAX_LINE:
        return None
    if llama_helper.status() != "ready":
        llama_helper.warm()
        waited = 0.0
        while llama_helper.status() == "loading" and waited < WAIT_FOR_LOAD_S:   # started by the mic tap: worth a short wait
            time.sleep(0.25)
            waited += 0.25
        if llama_helper.status() != "ready":
            logstore.info("talk-model", f"not ready ({llama_helper.status()}), the rules decide")
            return None
    t0 = time.monotonic()
    answers = _questions(line, t0 + ROUTE_TIMEOUT_S)
    got = check_route(line, answers)
    ms = int((time.monotonic() - t0) * 1000)
    # No words of the line are logged (it may name a hidden task): only what the model decided and how fast.
    if answers is None:
        logstore.warn("talk-model", f"no full answer in {ms} ms (limit {ROUTE_TIMEOUT_S} s), the rules decide")
    elif not got:
        logstore.info("talk-model", f"answer failed the guard in {ms} ms, the rules decide")
    else:
        logstore.info("talk-model", f"route={got['route']} intent={got['intent']} what={len(got['what'].split())} words in {ms} ms")
    return got if got and got["route"] != "unknown" else None


_FIRST_PERSON = re.compile(r"\b(?:my|me|mine|myself|i|i'm|i've|i'd|i'll|we|we're|we've|our|ours|us)\b", re.I)
_CONTACT = re.compile(r"\d[\d\s().-]{5,}\d|@|https?:|www\.|\.(?:com|net|org|io|co)\b", re.I)


def safe_for_cloud(text: str) -> bool:
    """A general question may go to Groq only when it says nothing about the person (no first person, no phone, email or link)."""
    line = (text or "").replace("\u2019", "'")
    return not _FIRST_PERSON.search(line) and not _CONTACT.search(line)


def canonical(got: dict) -> str:
    """A plain sentence the normal rules understand, built only from the guarded words."""
    what, when, intent = got["what"], got["when"], got["intent"]
    if intent == "remind":
        s = f"remind me {what} {when}"
    elif intent == "event":
        s = f"add event {what} {when}"
    elif intent == "complete":
        s = f"mark {what} done"
    elif intent == "move":
        s = f"move {what} to {when}"
    elif intent == "snooze":
        s = f"snooze {what}"
    elif intent == "query":
        s = f"what's on {when or 'today'}"
    else:
        s = f"add {what} {when}"
    return " ".join(s.split())


# --- chit-chat ---

def _name() -> str:
    try:
        import talk_knows
        return talk_knows.address()
    except Exception:
        return ""


def template(kind: str) -> str:
    n = _name()
    c = f", {n}" if n else ""
    return {
        "greet": f"Hello{c}. What can I do for you?",
        "morning": f"Good morning{c}. What can I do for you?",
        "night": f"Good night{c}. I'll keep quiet.",
        "thanks": "Anytime.",
        "how": f"I'm here and ready{c}.",
        "who": "I'm Sage. I keep your tasks, reminders and day in order.",
        "bye": f"See you{c}.",
    }.get(kind, "I'm here.")


def _system() -> str:
    try:
        from speaker import HONEST_PERSONA as persona
    except Exception:
        persona = "You are Sage, a calm, loyal butler-style assistant. "
    n = _name()
    return (persona + "Reply to the person's small talk in one or two short spoken sentences. Plain English only: no emojis, "
            "lists or markdown. You help with tasks, reminders and their day; never invent any of their data." +
            (f' Address them as "{n}".' if n else ""))


def reply(text: str, kind: Optional[str] = None) -> Tuple[bool, str]:
    """(ok, line). Blocking: call from a worker thread. Groq sees only the line (+ the name); a line that
    names the user's own data stays on the Pi (template), unless the local regex called it a greeting."""
    import canvas_thinker
    import talk_ask
    line = re.sub(r"\s+", " ", (text or "").strip())[:MAX_LINE]
    fallback = template(kind or ("thanks" if re.search(r"\bthank", line, re.I) else ""))
    if not (talk_ask.enabled() and line and canvas_thinker.groq_key()):
        return True, fallback
    if not kind:                      # only a line the local regex called chit-chat may leave the Pi;
        return True, fallback         # a model-judged "chat" line can hold the user's own data

    if not talk_ask._allowed():
        return True, fallback
    try:
        say = talk_ask._plain(talk_ask._groq(line, _system()))
    except Exception as e:
        print(f"Talk chat: Groq failed: {type(e).__name__}")
        return True, fallback
    return True, say or fallback


def prime() -> None:
    """Run the routing prompt once when the server comes up: llama-server keeps the long fixed part
    (cache_prompt), so a real turn only reads the new line and answers inside the time limit."""
    if not (ai_first_enabled() and llama_helper.talk_enabled()):     # brain-only server: Talk never routes
        return
    try:
        llama_helper.ask({"prompt": _route_prompt("hello"), "grammar": _GRAMMARS["kind"], "n_predict": 4, "temperature": 0,
                          "cache_prompt": True, "stream": False}, timeout=60)
    except Exception:
        pass


llama_helper.on_ready.append(prime)
