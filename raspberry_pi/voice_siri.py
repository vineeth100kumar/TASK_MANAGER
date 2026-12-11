"""The Siri shortcut's front door: everything Sage Talk can do, not only tasks.

Talk's own building blocks run first, in Talk's order and with no model call: what Sage knows about
you, your day, greetings, device commands (volume, music, lights, Work/Chill, the clock's alarms and
timers), and general questions. Anything else is a task or note and goes to voice_command (rules, then
Groq or the on-Pi model), which saves an unclear line to the Inbox as typed, so nothing is lost.
A shortcut has no screen to confirm on, so a command that Talk would confirm is run at once;
deleting by voice stays blocked.
"""
import asyncio
import datetime
from typing import Any, Awaitable, Callable, Dict, Optional

import talk_api
import voice_assistant
import voice_clock
import voice_command as vc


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
        if talk_intent.safe_for_cloud(text):           # a question about the person never leaves the Pi
            ok, say = await asyncio.to_thread(talk_ask.answer, text)
            return spoken(say, success=ok)
        return spoken(talk_api.PERSONAL_SAY)
    if rules.confidence < vc.LOW_CONFIDENCE and not dry_run:      # no task found: maybe a device command in other words
        guess = await voice_assistant.ask_groq(text)
        if guess and guess["intent"] not in ("none", "task"):
            try:
                return spoken(await _device(guess, run_client, after_device), understood=guess, engine="ai")
            except Exception as e:
                return {"success": False, "say": f"That didn't work: {e}", "error": str(e)}
    return await vc.handle(text, now, dry_run=dry_run, ctx=ctx)
