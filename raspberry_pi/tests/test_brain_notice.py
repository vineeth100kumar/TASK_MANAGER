"""The brain's notice job, Speaker._notice with it, and llama_helper.ask's timeout argument.

    cd raspberry_pi && python -m unittest tests.test_brain_notice
"""

import asyncio
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))

import brain  # noqa: E402
import brain_notice  # noqa: E402
import llama_helper  # noqa: E402
import speaker  # noqa: E402

HERE = Path(__file__).resolve().parent


class Fake(unittest.TestCase):
    """A real llama_helper talking to fake_llama_server."""

    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.log = d / "req.jsonl"
        (d / "m.gguf").write_bytes(b"x")
        env = {"SAGE_BRAIN": "1", "SAGE_TALK_LLM": "", "SAGE_DB_PATH": str(d / "t.db"),
               "SAGE_TALK_LLM_MODEL": str(d / "m.gguf"), "SAGE_TALK_LLAMA_SERVER": str(HERE / "fake_llama_server.py"),
               "FAKE_LLAMA_LOG": str(self.log), "SAGE_TALK_LLM_LOAD_S": "20", "SAGE_TALK_MIN_FREE_MB_LLM": "1200"}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(llama_helper.local_stt, "free_mb", return_value=3000)):
            p.start()
            self.addCleanup(p.stop)
        llama_helper.reset()
        self.addCleanup(llama_helper.reset)
        self.assertEqual(llama_helper.start(), "ready")
        self.sp = speaker.Speaker()
        self.said = []

        async def say(text, kind, meta=None, **kw):
            self.said.append(text)
        self.sp.say = say

    def answer(self, line, sleep=0):
        raw = line if isinstance(line, str) and line.startswith("{") else json.dumps({"line": line})
        Path(str(self.log) + ".ctl").write_text(json.dumps({"answer": raw, "sleep": sleep}))

    def notice(self, who="Priya Nair", body="Dinner at seven tomorrow, bring the tickets", kind="whatsapp"):
        facts = {"what": kind, "from": who, "_body_words": brain_notice.body_words(body)}
        t0 = time.monotonic()
        with redirect_stdout(io.StringIO()):
            asyncio.run(self.sp._notice(kind, facts, {"callMe": "Master Vineeth"}))
        self.took = time.monotonic() - t0
        return self.said[-1]

    def requests(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def template(self, who="Priya Nair"):
        return {speaker.notice_line("whatsapp", who, "Master Vineeth") for _ in range(8)}

    def test_good_line_used(self):
        self.answer("Priya Nair is on WhatsApp, sir.")
        self.assertEqual(self.notice(), "Priya Nair is on WhatsApp, sir.")

    def test_bad_lines_use_template(self):
        for bad in ("Someone is on WhatsApp, sir.",                         # no sender
                    "Priya Nair says bring the tickets.",                   # body word
                    "Priya Nair has sent 3 messages.",                      # digits
                    "Priya Nair " + "x" * 90):                              # too long
            self.answer(bad)
            self.assertIn(self.notice(), self.template(), bad)

    def test_digits_inside_sender_ok(self):
        self.answer("Mum 2 is on WhatsApp.")
        self.assertEqual(self.notice(who="Mum 2"), "Mum 2 is on WhatsApp.")

    def test_brain_off_uses_template_and_never_asks(self):
        self.answer("Priya Nair is on WhatsApp, sir.")
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": "0"}):
            self.assertIn(self.notice(), self.template())
        self.assertEqual(self.requests(), [])

    def test_timeout_uses_template_in_time(self):
        self.answer("Priya Nair is on WhatsApp, sir.", sleep=6)
        self.assertIn(self.notice(), self.template())
        self.assertLess(self.took, 4.5)

    def test_battery_and_other_kinds_use_templates(self):
        self.answer("Priya Nair is on WhatsApp, sir.")
        asyncio.run(self.sp._notice("battery", {"what": "phone battery low", "percent": 10}, {}))
        self.assertNotEqual(self.said[-1], "Priya Nair is on WhatsApp, sir.")
        self.assertEqual(self.requests(), [])

    def test_prompt_never_has_body(self):
        self.answer("Priya Nair is on WhatsApp, sir.")
        self.notice()
        prompt = self.requests()[0]["body"]["prompt"]
        for w in ("dinner", "seven", "tomorrow", "tickets"):
            self.assertNotIn(w, prompt.lower())
        self.assertIn("Priya Nair", prompt)
        self.assertIn("whatsapp", prompt)

    def test_prompt_ignores_underscore_keys(self):
        p = brain_notice.prompt({"kind": "email", "who": "Ann", "callMe": "sir", "_body_words": {"secretword"}, "_x": "leak"})
        self.assertNotIn("secretword", p)
        self.assertNotIn("leak", p)

    def test_ask_timeout_argument(self):
        self.answer("{}", sleep=1.5)
        t0 = time.monotonic()
        with mock.patch.object(llama_helper, "_fail") as fail:
            self.assertIsNone(llama_helper.ask({"prompt": "x"}, timeout=0.3))
        self.assertLess(time.monotonic() - t0, 1.2)
        fail.assert_called_once()
        self.assertFalse(llama_helper._ask_lock.locked())

    def test_ask_default_timeout_unchanged(self):
        self.answer("{}", sleep=0.5)
        with mock.patch.object(llama_helper, "_http", wraps=llama_helper._http) as http:
            self.assertIsNotNone(llama_helper.ask({"prompt": "x"}))
        self.assertEqual(http.call_args.args[2], llama_helper.timeout_s())


if __name__ == "__main__":
    unittest.main()
