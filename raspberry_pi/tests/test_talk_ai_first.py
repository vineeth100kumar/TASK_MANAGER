"""Sage Talk routes with the local model FIRST (llama stubbed; Groq mocked).

    cd raspberry_pi && python -m unittest tests.test_talk_ai_first
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_talk_more_commands as more  # noqa: E402

setUpModule = more.setUpModule


def turn(r, intent="none", what="", when="", ask=""):
    """What the fake model answers for one line: its kind, title, when and question back."""
    import talk_intent
    kind = next(k for k, v in talk_intent.KINDS.items() if v == (r, intent))
    return {"kind": kind, "title": what, "when": when, "ask": ask}


def fake_model(*turns):
    """llama_helper.ask that answers route()'s questions; each "kind" question starts the next turn (the last repeats)."""
    import talk_intent
    state = {"i": -1}

    def ask(body, timeout=None):
        q = next((k for k, v in talk_intent.QUESTIONS.items() if body["prompt"].split("<|eot_id|>")[0].endswith(v)), None)
        if q is None:                       # another helper's prompt (talk_gate, read): no answer
            return None
        if q == "kind":
            state["i"] = min(state["i"] + 1, len(turns) - 1)
        return {"content": turns[state["i"]][q]}
    return mock.patch("llama_helper.ask", side_effect=ask)


def route(r, intent="none", what="", when=""):
    return fake_model(turn(r, intent, what, when))


class AiFirst(more.Base):
    def setUp(self):
        super().setUp()
        import talk_ask
        talk_ask._calls.clear()
        self.addCleanup(talk_ask._calls.clear)
        for p in (mock.patch("llama_helper.talk_enabled", return_value=True), mock.patch("llama_helper.status", return_value="ready"),
                  mock.patch("canvas_thinker.groq_key", return_value="k")):
            p.start()
            self.addCleanup(p.stop)

    def test_user_example_is_general(self):
        with route("general"):
            u = self.understand("What is the meaning of a task manager?")
        self.assertEqual(u["command"]["intent"], "ask")
        self.assertNotIn("due", u["say"].lower())

    def test_general_goes_to_groq_line_only(self):
        res = mock.Mock(status_code=200)
        res.json.return_value = {"choices": [{"message": {"content": "About 8849 metres."}}]}
        self.add(title="Secret plan")
        with route("general"):
            u = self.understand("how tall is everest")
        with mock.patch("httpx.post", return_value=res) as post, mock.patch.object(more.base.talk_api, "herald_speak", return_value=True):
            r = self.commit(u["id"])
        self.assertEqual(r["say"], "About 8849 metres.")
        self.assertEqual(post.call_args.kwargs["json"]["messages"][1]["content"], "how tall is everest")
        self.assertNotIn("Secret", str(post.call_args))

    def test_music_never_goes_to_groq(self):
        for line in ("I want to listen to music", "play some music"):
            with route("general"):
                u = self.understand(line)
            self.assertEqual(u["command"]["intent"], "music", line)

    def test_privacy_guard(self):
        for line in ("what is my bank balance", "explain how I should invest", "what is 555 123 4567", "who is bob@x.com", "what is www.example.com"):
            with route("general"), mock.patch("talk_ask.answer") as ans:
                u = self.understand(line)
            self.assertNotEqual((u.get("command") or {}).get("intent"), "ask", line)
            self.assertTrue(u["say"].startswith("That sounds personal, so I'll keep it on the Pi."), line)
            ans.assert_not_called()

    def test_my_data(self):
        self.add(title="Call bank", dueDate=more.TODAY)
        with route("my_data"):
            u = self.understand("what tasks do I have")
        self.assertEqual((u["tier"], u["command"]["intent"]), ("read", "query"))
        with route("my_data", when="friday"):
            u = self.understand("is there anything on friday")
        self.assertEqual(u["command"]["intent"], "query")
        with route("my_data"):
            u = self.understand("am I busy tonight")        # rules don't parse it: today's answer
        self.assertEqual((u["tier"], u["command"]["intent"]), ("read", "query"))

    def test_command_rebuilt(self):
        with route("command", "remind", "call the bank", "tomorrow"):
            u = self.understand("I should probably call the bank tomorrow")
        self.assertEqual(u["command"]["intent"], "remind")
        self.assertEqual(u["command"]["engine"], "llm")
        self.assertEqual(u["tier"], "create")
        with route("command", "add", "buy eggs", ""):
            u = self.understand("ugh I forgot to buy eggs")
        self.assertEqual(u["command"]["intent"], "add")
        with route("command", "add", "buy a cake", ""):       # invented words: guard drops it, rules decide
            u = self.understand("ugh I forgot to buy eggs")
        self.assertNotEqual(u["command"].get("engine"), "llm")

    def test_command_device_uses_rules(self):
        with route("command", "device"):
            u = self.understand("play some music")
            u2 = self.understand("volume 40")
        self.assertEqual(u2["command"]["intent"], "volume")
        self.assertIn("intent", u["command"] or {"intent": 1})

    def test_chat(self):
        with route("chat"), mock.patch("httpx.post") as post, mock.patch.object(more.base.talk_api, "herald_speak", return_value=True):
            u = self.understand("thanks man")
            self.assertEqual(u["command"]["intent"], "chat")
            self.commit(u["id"])
            post.assert_not_called()                    # not a greeting-regex line: template only

    def test_unknown_timeout_failure_use_rules(self):
        for ans in ({"content": "unknown"}, None, {"content": "junk"}):
            with mock.patch("llama_helper.ask", return_value=ans):
                u = self.understand("what is an astronaut")
            self.assertEqual(u["command"]["intent"], "ask")           # rules-first regex still answers
            with mock.patch("llama_helper.ask", return_value=ans):
                self.assertEqual(self.understand("add buy milk")["command"]["intent"], "add")

    def test_model_off_or_not_ready_uses_rules(self):
        with mock.patch("llama_helper.talk_enabled", return_value=False), route("chat") as ask:
            u = self.understand("add buy milk")
        ask.assert_not_called()
        self.assertEqual(u["command"]["intent"], "add")
        with mock.patch("llama_helper.status", return_value="off"), mock.patch("llama_helper.warm") as warm, route("chat") as ask:
            u = self.understand("add buy milk")
        ask.assert_not_called()
        warm.assert_called_once()
        self.assertEqual(u["command"]["intent"], "add")

    def test_switches(self):
        for env in ({"SAGE_TALK_AI_FIRST": "0"}, {"SAGE_TALK_CHAT": "0"}):
            with mock.patch.dict(os.environ, env), route("chat") as ask:
                u = self.understand("add buy milk")
            ask.assert_not_called()
            self.assertEqual(u["command"]["intent"], "add")

    def test_ask_back_answer_comes_first(self):
        import talk_session
        item = self.add(title="Call bank", dueDate=more.TOMORROW)
        talk_session.note("default", item["id"], "Call bank", "add")
        talk_session.ask("default", "remind", item["id"], ["Yes", "No"])
        with route("chat") as ask:
            u = self.understand("no")
        ask.assert_not_called()
        self.assertEqual(u["say"], "Okay.")

    def test_delete_still_blocked(self):
        with route("chat") as ask:
            u = self.understand("delete all my tasks")
        ask.assert_not_called()
        self.assertEqual(u["tier"], "blocked")
        with route("command", "add", "delete the report", ""):
            self.assertEqual(self.understand("please delete the report")["tier"], "blocked")

    def test_follow_up_and_remember_beat_general_chat(self):
        import talk_session
        item = self.add(title="Call bank", dueDate=more.TOMORROW)
        talk_session.note("default", item["id"], "Call bank", "add")
        with route("chat"):
            u = self.understand("mark it done")
        self.assertEqual(u["command"]["intent"], "complete")
        with route("general"), mock.patch("talk_ask.answer") as ans:
            u = self.understand("remember that the gate code is 4411")
        self.assertNotEqual((u.get("command") or {}).get("intent"), "ask")
        ans.assert_not_called()

    def test_statement_reminder_gets_a_clean_title(self):
        # The model's `what` may keep "I have"; the rules clean it the same way as a line read without the model.
        line = "Remind me that I have Martin Garak's concert on 14th of March, 2027."
        for what in ("Martin Garak's concert", "I have Martin Garak's concert"):
            with self.subTest(what), route("command", "remind", what, "14th of March 2027"):
                u = self.understand(line)
            self.assertEqual((u["command"]["title"], u["command"]["date"]), ("Martin Garak's concert", "2027-03-14"))

    def test_model_outcome_is_logged_without_the_words(self):
        import talk_intent
        with route("command", "remind", "Secret plan", "tomorrow"), mock.patch.object(talk_intent.logstore, "info") as info:
            self.understand("remind me about the Secret plan tomorrow")
        line = " ".join(str(c.args) for c in info.call_args_list if c.args[0] == "talk-model")
        self.assertIn("route=command intent=remind", line)
        self.assertNotIn("Secret", line)
        with mock.patch("llama_helper.ask", return_value=None), mock.patch.object(talk_intent.logstore, "warn") as warn:
            self.understand("remind me to call mom tomorrow")
        self.assertIn("no full answer", str(warn.call_args))


    def test_questions_in_turn_kind_then_title_then_when(self):
        with route("command", "remind", "dentist", "tomorrow at 5") as ask:
            self.understand("oh and the dentist thing tomorrow at 5, remind me")
        asked = [c.args[0]["prompt"].split("<|eot_id|>")[0].rsplit("\n", 1)[-1] for c in ask.call_args_list]
        self.assertEqual(asked[:3], ["What kind is it?", "What is its title?", "When?"])     # then the am/pm check of "5"
        with route("command", "device") as ask:
            self.understand("play some music")
        self.assertEqual(ask.call_count, 1)                    # a device line needs only its kind

    def test_model_title_and_kind_win_over_confident_rules(self):
        with route("command", "remind", "turn off the lights", "at 10pm"):
            u = self.understand("remind me to turn off the lights at 10pm")
        self.assertEqual((u["command"]["intent"], u["command"]["title"], u["command"]["time"]), ("remind", "Turn off the lights", "22:00"))
        with route("command", "add", "milk and eggs", ""):
            u = self.understand("add buy milk and eggs to my list")
        self.assertEqual(u["command"]["title"], "Milk and eggs")

    def test_rules_keep_the_day_the_model_left_out(self):
        with route("command", "remind", "pay rent", ""):
            u = self.understand("remind me to pay rent on friday")
        self.assertEqual((u["command"]["title"], u["command"]["date"]), ("Pay rent", "2026-12-11"))

    def test_invented_title_goes_to_the_rules(self):
        with route("command", "remind", "pay the electricity bill", "friday"):
            u = self.understand("remind me about rent on friday")
        self.assertEqual(u["command"]["title"], "Rent")


    def test_event_with_no_day_keeps_the_model_title(self):
        with route("command", "event", "team dinner", ""):
            u = self.understand("so we've got this team dinner thing")
        self.assertEqual((u["command"]["intent"], u["command"]["title"]), ("add", "Team dinner"))


if __name__ == "__main__":
    unittest.main()


class RouteSpeed(unittest.TestCase):
    def test_double_greeting(self):
        import talk_intent
        self.assertEqual(talk_intent.greeting("Hello. Hi."), "greet")
        self.assertIsNone(talk_intent.greeting("Hello. Add milk."))

    def test_prompt_fits_context_and_primes(self):
        import llama_helper
        import talk_intent
        self.assertIn(talk_intent.prime, llama_helper.on_ready)
        self.assertLess(len(talk_intent._route_prompt("x" * talk_intent.MAX_LINE)) / 3, 2048)   # ~3+ chars a token
