"""Sage Talk answers general-knowledge questions with Groq (text only). Groq is always mocked.

    cd raspberry_pi && python -m unittest tests.test_talk_ask
"""
import datetime
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_talk_more_commands as more  # noqa: E402

setUpModule = more.setUpModule
POSITIVE = ["what is an astronaut", "what is 2 plus 2", "who was Napoleon", "What's the capital of France?",
            "how far is the moon", "define serendipity", "calculate 12 times 8", "2 + 2", "when did the Titanic sink"]
NEGATIVE = ["what tasks are left today", "what alarms do I have", "add a task to buy milk", "what is my next event",
            "turn the volume up", "what's next", "what's playing", "how many tasks do I have", "buy milk",
            "what is the time", "who is calling me"]


class Detect(unittest.TestCase):
    def test_positive(self):
        import talk_ask
        for t in POSITIVE:
            self.assertTrue(talk_ask.is_question(t), t)

    def test_negative(self):
        import talk_ask
        for t in NEGATIVE:
            self.assertFalse(talk_ask.is_question(t), t)

    def test_switch_off(self):
        import talk_ask
        with mock.patch.dict(os.environ, {"SAGE_TALK_ASK": "0"}):
            self.assertFalse(talk_ask.is_question("what is an astronaut"))
            self.assertEqual(talk_ask.answer("what is an astronaut"), (False, talk_ask.FAILED))


class Flow(more.Base):
    def setUp(self):
        super().setUp()
        import talk_ask
        talk_ask._calls.clear()
        self.addCleanup(talk_ask._calls.clear)
        p = mock.patch("canvas_thinker.groq_key", return_value="k")
        p.start()
        self.addCleanup(p.stop)

    def fake(self, content="An astronaut travels into space."):
        res = mock.Mock(status_code=200)
        res.json.return_value = {"choices": [{"message": {"content": content}}]}
        return mock.patch("httpx.post", return_value=res)

    def test_understand_then_commit(self):
        for q in POSITIVE[:3]:
            u = self.understand(q)
            self.assertEqual((u["tier"], u["command"]["intent"]), ("read", "ask"), q)
        with self.fake("**An astronaut** is a person trained to travel in space.\n- yes") as post, \
                mock.patch.object(more.base.talk_api, "herald_speak", return_value=True) as speak:
            r = self.commit(self.understand("what is an astronaut")["id"])
        self.assertTrue(r["ok"])
        self.assertNotIn("*", r["say"])
        self.assertNotIn("\n", r["say"])
        self.assertTrue(r["spoken"])
        speak.assert_called_once()
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["max_tokens"], 120)
        self.assertEqual(post.call_args.kwargs["timeout"], 8)
        self.assertEqual(body["messages"][1], {"role": "user", "content": "what is an astronaut"})
        self.assertEqual(self.rows(), [])                   # nothing saved

    def test_not_ask(self):
        for q in NEGATIVE:
            u = self.understand(q)
            self.assertNotEqual((u.get("command") or {}).get("intent"), "ask", q)

    def test_saved_data_never_sent(self):
        self.add(title="Secret plan for Acme", status="todo")
        with self.fake() as post:
            self.commit(self.understand("what is an astronaut")["id"])
        self.assertNotIn("Secret", str(post.call_args))

    def test_no_key(self):
        with mock.patch("canvas_thinker.groq_key", return_value=""), mock.patch("httpx.post") as post:
            r = self.commit(self.understand("who was Napoleon")["id"])
        self.assertEqual((r["ok"], r["say"]), (False, "I couldn't look that up right now."))
        post.assert_not_called()

    def test_timeout_and_error(self):
        import httpx
        with mock.patch("httpx.post", side_effect=httpx.ReadTimeout("slow")):
            r = self.commit(self.understand("who was Napoleon")["id"])
        self.assertEqual((r["ok"], r["say"]), (False, "I couldn't look that up right now."))
        with mock.patch("httpx.post", return_value=mock.Mock(status_code=500)):
            r = self.commit(self.understand("who was Napoleon")["id"])
        self.assertFalse(r["ok"])
        self.assertNotIn("spoken", r)

    def test_switch_off_in_understand(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_ASK": "0"}):
            u = self.understand("what is an astronaut")
        self.assertNotEqual((u.get("command") or {}).get("intent"), "ask")

    def test_rate_limit(self):
        import talk_ask
        with self.fake() as post:
            for _ in range(talk_ask.MAX_PER_HOUR):
                self.assertTrue(talk_ask.answer("what is an astronaut")[0])
            self.assertEqual(talk_ask.answer("what is an astronaut"), (False, talk_ask.BUSY))
            self.assertEqual(post.call_count, talk_ask.MAX_PER_HOUR)
            talk_ask._calls.clear()
            talk_ask._calls.extend([1.0] * talk_ask.MAX_PER_HOUR)    # an hour ago: free again
            self.assertTrue(talk_ask.answer("what is an astronaut")[0])

    def test_length_cap(self):
        import talk_ask
        with self.fake() as post:
            talk_ask.answer("what is " + "x" * 500)
        self.assertEqual(len(post.call_args.kwargs["json"]["messages"][1]["content"]), talk_ask.MAX_QUESTION)


class Privacy(unittest.TestCase):
    def test_no_audio_in_ask_path(self):
        src = (Path(__file__).resolve().parent.parent / "talk_ask.py").read_text()
        code = src.split('"""', 2)[2]                      # past the docstring, which says "never audio"
        self.assertFalse(re.search(r"audio|wav|voice_stt|local_stt|transcri|files=|multipart", code, re.I))


if __name__ == "__main__":
    unittest.main()
