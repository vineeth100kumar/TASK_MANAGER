"""The Siri shortcut's front door: everything Sage Talk can do, not only tasks.

Talk's own building blocks run first, in Talk's order and with no model call: what Sage knows about
you, your day, greetings, device commands (volume, music, lights, Work/Chill, the clock's alarms and
timers), and general questions. Then tasks, reminders and events: clear lines are read by the rules,
unclear ones by the on-Pi model (private lines never go to Groq, only general questions do). A line
nothing understands is dropped with a spoken "saved nothing", never saved to the Inbox as typed.
A shortcut has no screen to confirm on, so a command that Talk would confirm is run at once;
deleting by voice stays blocked.
"""
import asyncio
import datetime
import re
from typing import Any, Awaitable, Callable, Dict, Optional

import talk_api
import voice_assistant
import voice_clock
import voice_command as vc


SAVE_WITHOUT_MODEL = 0.6      # with the model off or slow, a line with a cue the rules half-trust is still saved; less is dropped
NOT_SURE = "I didn't get that, so I saved nothing."
_FILLER = re.compile(r"\b(?:hey|ok|okay|sage|um+|uh+|hm+|mm+|oh|ah|so|well|yes|yeah|yep|no|nope|nothing|nevermind|never mind|forget it|"
                     r"forget that|cancel that|oops|sorry|thanks|thank you|test|testing|hello|hi)\b", re.I)


def _nothing(text: str) -> bool:
    """Only noise, filler or a take-back ("um", "nevermind", just the name): there is nothing to do or save."""
    left = _FILLER.sub(" ", text or "")
    return not re.findall(r"[^\W\d_]{2,}|\d", left)


async def _device(cmd: dict, run_client, after_device) -> str:
    if cmd["intent"] in voice_assistant._CLIENT or cmd["intent"] == "alarm_list":       # the clock's alarms and timers
        return await run_client(cmd)
    done = await voice_assistant.execute(cmd)
    if done.get("event") == "life-mode" and after_device:
        await after_device(done)
    return str(done.get("say") or "Done.")


async def handle(text: str, now: datetime.datetime, dry_run: bool,
                 run_client: Callable[[dict], Awaitable[str]],
                 after_device: Optional[Callable[[dict], Awaitable[None]]] = None) -> Dict[str, Any]:
    import talk_ask
    import talk_intent
    import talk_knows
    import talk_session
    ctx = vc.load_context()                            # open items only: hidden tasks are left out

    def spoken(say: str, **more) -> Dict[str, Any]:
        return {"success": True, "say": say, "engine": "talk", **more}

    if not text.strip():
        return {"success": False, "say": "I didn't catch anything.", "clarify": True}
    if _nothing(text) and not talk_intent.greeting(text):
        return {"success": True, "say": "Okay, nothing saved.", "engine": "talk"}
    if talk_session.enabled():                         # "Talk knows you": it stays on the Pi
        fact = talk_knows.remember_fact(text)
        if fact:
            if dry_run:
                return spoken(f"Would remember: {fact}", dryRun=True)
            import memory
            ok = await asyncio.to_thread(memory.remember, fact)
            return spoken("Got it, I'll remember that." if ok else "I can't keep phone numbers, emails or links.")
        if talk_knows.is_know(text):
            return spoken(talk_knows.know_line())
        line = talk_knows.day_answer(text, now, lambda: ctx.items)
        if line:
            return spoken(line)
    kind = talk_intent.greeting(text)
    if kind and not dry_run:
        if kind == "night":                            # "good night" also turns sleep mode on
            import speaker
            await asyncio.to_thread(speaker.speaker.apply_quiet, "sleep")
            return spoken(talk_intent.template("night"))
        return spoken((await asyncio.to_thread(talk_intent.reply, text, kind))[1])
    device = voice_clock.parse(text, now) or voice_assistant.parse_device(text)
    if device:
        if dry_run:
            return spoken(f"Understood as {device['intent']}", understood=device, dryRun=True)
        try:
            return spoken(await _device(device, run_client, after_device), understood=device)
        except Exception as e:
            return {"success": False, "say": f"That didn't work: {e}", "error": str(e)}
    if talk_api._DELETE_WORDS.match(text):
        return {"success": False, "say": talk_api.BLOCKED_SAY}
    rules = await asyncio.to_thread(vc.understand_rules, text, now, ctx)
    asking = talk_ask.is_question(text) or talk_ask.is_definition(text)
    if rules.intent in ("add", "query") and asking and talk_ask.enabled() and not dry_run:
        return await _question(text)

    async def run(cmd) -> Dict[str, Any]:
        cmd.raw = cmd.raw or text
        if dry_run:
            return spoken(f"Understood as {cmd.intent}: {cmd.title or cmd.target or cmd.query or ''}".strip(), understood=cmd.public(), dryRun=True)
        done = await vc.execute(cmd, now, ctx)
        return {"success": True, "understood": cmd.public(), "engine": cmd.engine, **{k: v for k, v in done.items() if k != "record"}}

    makes = rules.intent in ("add", "remind", "event", "note", "habit")
    # A cue: an add/remind word or a day, time or repeat. Without one, "buy milk" and "zxq flarn" look alike to the rules.
    cue = bool(talk_intent._ADDISH.search(text) or rules.date or rules.time or rules.in_minutes or rules.repeat or rules.intent != "add")
    if not makes or (rules.confidence >= vc.ASK_AI_BELOW and cue):    # sure, or it changes/asks about what exists (which asks back when unsure)
        return await run(rules)
    if dry_run:
        return spoken("Not sure what that is; nothing would be saved.", dryRun=True)
    # The rules are not sure. The on-Pi model decides what it is (private lines never go to Groq);
    # a line that is not a command is answered or dropped, and never saved to the Inbox as typed.
    ai = await asyncio.to_thread(talk_intent.route, text)
    if not ai:
        if cue and rules.confidence >= SAVE_WITHOUT_MODEL:
            return await run(rules)              # the model is off or slow: a line with a cue still counts
        return spoken(NOT_SURE)
    route = ai["route"]
    if route == "command" and ai["intent"] in ("add", "remind", "event", "complete", "move", "snooze"):
        new = await asyncio.to_thread(vc.understand_rules, talk_intent.canonical(ai), now, ctx)
        if ai["intent"] == "event" and new.intent == "add" and (new.date or new.time):
            new.intent = "event"
        if new.intent == ai["intent"] and new.confidence >= vc.LOW_CONFIDENCE:
            new.engine, new.raw = "local", text
            return await run(new)
        return spoken(NOT_SURE)
    if route == "command" and ai["intent"] == "device":      # a device command in other words (not private): Groq may read it
        guess = await voice_assistant.ask_groq(text)
        if guess and guess["intent"] not in ("none", "task"):
            try:
                return spoken(await _device(guess, run_client, after_device), understood=guess, engine="ai")
            except Exception as e:
                return {"success": False, "say": f"That didn't work: {e}", "error": str(e)}
        return spoken(NOT_SURE)
    if route == "my_data":
        when = ai.get("when") or ""
        q = await asyncio.to_thread(vc.understand_rules, f"what's on {when}" if when else "what's on today", now, ctx)
        return await run(q) if q.intent == "query" else spoken(NOT_SURE)
    if route == "general":
        return await _question(text)
    if route == "chat":
        return spoken((await asyncio.to_thread(talk_intent.reply, text, None))[1])
    if route == "clarify":
        return spoken(ai["ask"])                 # Siri cannot take an answer back, but it can say what was unclear
    return spoken(NOT_SURE)


async def _question(text: str) -> Dict[str, Any]:
    """A general question: Groq sees only the line, and only when it says nothing about the person."""
    import talk_ask
    import talk_intent
    if not talk_intent.safe_for_cloud(text):
        return {"success": True, "say": talk_api.PERSONAL_SAY, "engine": "talk"}
    ok, say = await asyncio.to_thread(talk_ask.answer, text)
    return {"success": ok, "say": say, "engine": "talk"}
