"""The brain's "worth saying?" job: code rules first, the model may only turn a say into silence.

    cd raspberry_pi && python -m unittest tests.test_brain_worth
"""

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))

import brain  # noqa: E402
import brain_worth  # noqa: E402
import llama_helper  # noqa: E402
import speaker  # noqa: E402

HERE = Path(__file__).resolve().parent
WA = "net.whatsapp.WhatsApp"
BODY = "Thanks, the parcel arrived safely"


class Worth(unittest.TestCase):

    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.log = d / "req.jsonl"
        (d / "m.gguf").write_bytes(b"x")
        env = {"SAGE_BRAIN": "1", "SAGE_TALK_LLM": "", "SAGE_DB_PATH": str(d / "t.db"),
               "SAGE_TALK_LLM_MODEL": str(d / "m.gguf"), "SAGE_TALK_LLAMA_SERVER": str(HERE / "fake_llama_server.py"),
               "FAKE_LLAMA_LOG": str(self.log), "SAGE_TALK_LLM_LOAD_S": "20", "SAGE_TALK_MIN_FREE_MB_LLM": "1200"}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(llama_helper.local_stt, "free_mb", return_value=3000),
                  mock.patch.object(speaker, "has_output", return_value=True),
                  mock.patch.object(speaker, "in_quiet", return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        llama_helper.reset()
        self.addCleanup(llama_helper.reset)
        self.assertEqual(llama_helper.start(), "ready")
        self.sp = speaker.Speaker()
        self.sp.loop = mock.Mock()
        self.sp.phone = mock.Mock(home=True)
        self.said = []
        self.sp._rank_stats = lambda: {}
        self.sp._save_rank_stats = lambda now: None

        async def notice(kind, facts, settings):
            self.said.append(kind)
        self.sp._notice = notice

    def answer(self, word, prob=0.95, sleep=0):
        Path(str(self.log) + ".ctl").write_text(json.dumps({
            "answer": json.dumps({"say": word}), "tokens": [["{\"", 0.99], ["say", 0.99], [word, prob]], "sleep": sleep}))

    def requests(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def notify(self, app=WA, title="Priya Nair", **extra):
        """One notification through on_phone_notification, the scheduled coroutine run to the end."""
        def run(coro, loop):
            asyncio.run(coro)
        with mock.patch.object(speaker.asyncio, "run_coroutine_threadsafe", side_effect=run), redirect_stdout(io.StringIO()):
            self.sp.on_phone_notification({"appId": app, "title": title, "message": BODY, "important": True, **extra})

    def last(self):
        return self.sp._herald[-1] if self.sp._herald else {}

    def test_confident_no_is_silent_with_reason(self):
        self.answer("no", 0.9)
        self.notify()
        self.assertEqual(self.said, [])
        self.assertEqual((self.last()["action"], self.last()["why"]), ("silent", "brain: low value"))

    def test_low_confidence_no_is_said(self):
        self.answer("no", 0.7)
        self.notify()
        self.assertEqual(self.said, ["whatsapp"])
        self.assertEqual(self.last()["action"], "announced")

    def test_yes_is_said(self):
        self.answer("yes", 0.95)
        self.notify()
        self.assertEqual(self.said, ["whatsapp"])

    def test_timeout_is_said(self):
        self.answer("no", 0.95, sleep=4)
        self.notify()
        self.assertEqual(self.said, ["whatsapp"])

    def test_garbage_answer_is_said(self):
        Path(str(self.log) + ".ctl").write_text(json.dumps({"answer": "nope"}))
        self.notify()
        self.assertEqual(self.said, ["whatsapp"])

    def test_brain_off_says_and_never_asks(self):
        self.answer("no", 0.99)
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": "0"}):
            self.notify()
        self.assertEqual(self.said, ["whatsapp"])
        self.assertEqual(self.requests(), [])

    def test_code_rules_win_ignored_app_never_reaches_the_model(self):
        self.answer("yes")
        self.notify(app="in.swiggy.ios")
        self.notify(title="+91 98765 43210")           # unknown number
        self.assertEqual(self.said, [])
        self.assertEqual(self.requests(), [])

    def test_ordinary_message_stays_in_the_digest_without_the_model(self):
        self.answer("yes")
        with mock.patch.object(speaker.asyncio, "run_coroutine_threadsafe") as run:
            self.sp.on_phone_notification({"appId": WA, "title": "Ben", "message": BODY})
            run.call_args.args[0].close()
        self.assertEqual(self.last()["action"], "held")
        self.assertEqual(self.requests(), [])

    def test_calls_bypass_the_model(self):
        self.answer("no", 0.99)
        self.notify(title="+91 98765 43210", category="incoming call")
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.said, ["unknowncall"])

    def test_prompt_never_has_body_and_names_the_inputs(self):
        self.answer("yes")
        self.notify()
        body = self.requests()[0]["body"]
        for w in ("thanks", "parcel", "safely"):
            self.assertNotIn(w, body["prompt"].lower())
        for w in ("whatsapp", "Priya Nair", "new sender", "home", "interrupt"):
            self.assertIn(w, body["prompt"])
        self.assertRegex(body["prompt"], r"\d\d:\d\d")
        self.assertEqual((body["n_predict"], body["n_probs"]), (8, 5))

    def test_rank_regular_in_prompt(self):
        self.answer("yes")
        with mock.patch.object(speaker.sender_rank, "is_regular", return_value=True):
            self.notify()
        self.assertIn("regular sender", self.requests()[0]["body"]["prompt"])

    def test_check_needs_the_probability_of_the_word(self):
        ok = lambda probs, say="no": brain_worth.check({"_probs": probs}, {"say": say})[0]  # noqa: E731
        self.assertTrue(ok([{"token": "no", "logprob": -0.1}]))
        self.assertFalse(ok([{"token": "no", "logprob": -0.5}]))        # 0.61
        self.assertFalse(ok([{"token": "yes", "logprob": -0.01}]))      # wrong word
        self.assertFalse(ok(None))
        self.assertFalse(ok([{"token": "no"}]))
        self.assertFalse(ok([{"token": "no", "logprob": -0.1}], say="maybe"))

    def test_prompt_ignores_underscore_keys(self):
        p = brain_worth.prompt({"kind": "email", "who": "Ann", "_body": "leak", "_probs": "x"})
        self.assertNotIn("leak", p)


if __name__ == "__main__":
    unittest.main()
