"""Sage Talk reads any wording (local model, stubbed) and chats. llama_helper and Groq are always mocked.

    cd raspberry_pi && python -m unittest tests.test_talk_intent
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_talk_more_commands as more  # noqa: E402

setUpModule = more.setUpModule


def model(intent, what="", when=""):
    out = {"content": json.dumps({"intent": intent, "what": what, "when": when})}
    return mock.patch("llama_helper.ask", return_value=out)


class Guard(unittest.TestCase):
    def test_check(self):
        import talk_intent as ti
        self.assertEqual(ti.check("I need milk", {"intent": "add", "what": "milk", "when": ""})["what"], "milk")
        self.assertIsNone(ti.check("I need milk", {"intent": "add", "what": "milk and eggs", "when": ""}))
        self.assertIsNone(ti.check("I need milk", {"intent": "delete", "what": "milk", "when": ""}))
        self.assertIsNone(ti.check("I need milk", {"intent": "add", "what": "milk", "when": "tomorrow"}))
        self.assertIsNone(ti.check("call mom", {"intent": "add", "what": "", "when": ""}))
        self.assertEqual(ti.check("call mom at 6", {"intent": "remind", "what": "call mom", "when": "at 6pm"})["when"], "at 6pm")
        self.assertEqual(ti.check("hey", {"intent": "chat", "what": "invented", "when": ""})["what"], "")

    def test_greeting_regex(self):
        import talk_intent as ti
        for t in ("hello", "Hi!", "hey sage", "thanks", "thank you so much", "how are you?", "who are you", "good night", "good evening"):
            self.assertTrue(ti.greeting(t), t)
        for t in ("hi buy milk", "add hello", "thanks for nothing, delete it", "what is my day"):
            self.assertIsNone(ti.greeting(t), t)
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}):
            self.assertIsNone(ti.greeting("hello"))


class Flow(more.Base):
    def setUp(self):
        super().setUp()
        import talk_ask
        talk_ask._calls.clear()
        self.addCleanup(talk_ask._calls.clear)
        for p in (mock.patch("llama_helper.talk_enabled", return_value=True), mock.patch("canvas_thinker.groq_key", return_value="k")):
            p.start()
            self.addCleanup(p.stop)

    def test_varied_phrasings_get_cards(self):
        cases = [("mom needs a call, nag me at 6", "remind", "call mom", "at 6", "remind"),
                 ("I need milk", "add", "milk", "", "add"),
                 ("put dentist on friday 4pm", "event", "dentist", "friday 4pm", "event"),
                 ("the report is all wrapped up", "complete", "report", "", "complete")]
        for text, intent, what, when, want in cases:
            self.add(title="Report")
            with model(intent, what, when):
                u = self.understand(text)
            self.assertEqual(u["command"]["intent"], want, text)
            self.assertEqual(u["command"]["engine"], "llm", text)
            self.assertIn(u["tier"], ("create", "change"), text)
            self.assertEqual(u["heard"], text)

    def test_model_off_is_old_behaviour(self):
        with mock.patch("llama_helper.talk_enabled", return_value=False), mock.patch("llama_helper.ask") as ask:
            u = self.understand("mom needs a call, nag me at 6")
        ask.assert_not_called()
        self.assertNotEqual(u["command"].get("engine"), "llm")
        with mock.patch("llama_helper.ask", return_value=None):
            self.assertNotEqual(self.understand("I need milk")["command"].get("engine"), "llm")

    def test_invented_what_rejected(self):
        with model("add", "buy a birthday cake", ""):
            u = self.understand("I need milk")
        self.assertNotEqual(u["command"].get("engine"), "llm")
        with mock.patch("llama_helper.ask", return_value={"content": "not json"}):
            self.assertNotEqual(self.understand("I need milk")["command"].get("engine"), "llm")

    def test_clear_commands_skip_model(self):
        with mock.patch("llama_helper.ask") as ask:
            self.understand("add buy milk")
        ask.assert_not_called()

    def test_greeting_without_model(self):
        with mock.patch("llama_helper.ask") as ask, mock.patch("canvas_thinker.groq_key", return_value=""):
            u = self.understand("hello")
            self.assertEqual((u["tier"], u["command"]["intent"]), ("read", "chat"))
            with mock.patch.object(more.base.talk_api, "herald_speak", return_value=True) as speak:
                r = self.commit(u["id"])
        ask.assert_not_called()
        self.assertTrue(r["ok"])
        self.assertTrue(r["say"].startswith("Hello"))
        speak.assert_called_once()

    def test_chat_line_only_goes_to_groq(self):
        self.add(title="Secret plan for Acme", status="todo")
        res = mock.Mock(status_code=200)
        res.json.return_value = {"choices": [{"message": {"content": "Quite well, thank you."}}]}
        with mock.patch("httpx.post", return_value=res) as post, mock.patch.object(more.base.talk_api, "herald_speak", return_value=True):
            r = self.commit(self.understand("how are you")["id"])
        self.assertEqual(r["say"], "Quite well, thank you.")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["messages"][1], {"role": "user", "content": "how are you"})
        self.assertNotIn("Secret", str(post.call_args))
        self.assertNotIn("Acme", str(post.call_args))

    def test_model_chat_and_personal_stays_local(self):
        with model("chat"):
            u = self.understand("purple pangolins are lovely")
        self.assertEqual(u["command"]["intent"], "chat")
        with mock.patch("httpx.post") as post, mock.patch.object(more.base.talk_api, "herald_speak", return_value=True):
            r = self.commit(u["id"])                                  # model-judged chat: template, no Groq
            post.assert_not_called()
            import talk_intent
            ok, say = talk_intent.reply("my tasks are boring", None)      # names own data: template, no Groq
        post.assert_not_called()
        self.assertTrue(ok and say)

    def test_unsure_card_wording(self):
        with mock.patch("llama_helper.talk_enabled", return_value=False):
            u = self.understand("zzz qqq")
        if u["card"] and u["card"]["kind"] == "unsure":
            self.assertEqual(u["say"], "Sorry, I didn't get that. Could you say it another way?")

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}), mock.patch("llama_helper.ask") as ask:
            u = self.understand("hello")
            self.understand("I need milk")
        ask.assert_not_called()
        self.assertNotEqual((u.get("command") or {}).get("intent"), "chat")


if __name__ == "__main__":
    unittest.main()
