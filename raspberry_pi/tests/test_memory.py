"""memory.py (the local AI's memory), the brain passing it into prompts, and /api/brain/memory.

    cd raspberry_pi && python -m unittest tests.test_memory
"""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "mem-test.db"))

import brain  # noqa: E402
import brain_notice  # noqa: E402
import brain_tidy  # noqa: E402
import llama_helper  # noqa: E402
import memory  # noqa: E402

HERE = Path(__file__).resolve().parent


class Mem(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"SAGE_DB_PATH": str(self.d / "t.db")})
        p.start()
        self.addCleanup(p.stop)
        self.dir = self.d / "brain-memory"

    def test_caps(self):
        self.assertTrue(memory.set_user("x" * 2000))
        self.assertEqual(len(memory.user()), 1500)
        for i in range(70):
            self.assertTrue(memory.remember(f"fact number {i} word{i}"))
        facts = memory.all()
        self.assertEqual(len(facts), 60)
        self.assertEqual(facts[0]["text"], "fact number 10 word10")  # oldest dropped
        self.assertEqual([f["index"] for f in facts], list(range(60)))
        self.assertTrue(memory.remember("y" * 300))
        self.assertEqual(len(memory.all()[-1]["text"]), 160)
        lines = (self.dir / "MEMORY.md").read_text().splitlines()
        self.assertTrue(all(len(ln) == 11 + len(f["text"]) and ln[4] == "-" for ln, f in zip(lines, memory.all())))

    def test_refusals(self):
        for bad in ("call me on 9876543210", "call 98765 43210", "my number is +91 98765 43210", "phone 555-123-4567",
                    "mail ann@example.com", "see https://example.com/x", "visit www.example.org", "", "   "):
            self.assertFalse(memory.remember(bad), bad)
            self.assertFalse(memory.set_user(bad) if bad.strip() else False, bad)
        self.assertEqual(memory.all(), [])
        self.assertTrue(memory.remember("Birthday is 2026-12-08, likes tea"))  # a date is not a phone number

    def test_dedupe_and_forget(self):
        memory.remember("Likes strong tea")
        memory.remember("likes STRONG tea  ")
        memory.remember("Has a dog called Biscuit")
        self.assertEqual([f["text"] for f in memory.all()], ["Likes strong tea", "Has a dog called Biscuit"])
        self.assertFalse(memory.forget(5))
        self.assertFalse(memory.forget(-1))
        self.assertTrue(memory.forget(0))
        self.assertEqual([f["text"] for f in memory.all()], ["Has a dog called Biscuit"])

    def test_context(self):
        memory.set_user("Call the user sir. " * 60)
        for t in ("Likes strong tea in the morning", "Has a dog called Biscuit", "Dog walks at six with Biscuit the dog",
                  "Works on the garage project", "Dog food is bought on Sunday"):
            memory.remember(t)
        ctx = memory.context("walk the dog Biscuit")
        self.assertLessEqual(len(ctx), 600)
        self.assertIn("Biscuit", ctx)
        self.assertNotIn("tea", ctx)
        self.assertNotIn("garage", ctx)
        self.assertEqual(memory.context("zzz qqq").strip(), " ".join(memory.user().split())[:600])

    def test_seed_from_settings_never_phone(self):
        with mock.patch("speaker.get_settings", return_value={"callMe": "Master Vineeth"}), \
             mock.patch("notifier.get_prefs", return_value={"timezone": "Asia/Kolkata", "timezoneChosen": True}):
            self.assertEqual(memory.user(), "Call the user Master Vineeth. Time zone: Asia/Kolkata.")
        # seeded once: changed settings do not rewrite it
        with mock.patch("speaker.get_settings", return_value={"callMe": "Other"}):
            self.assertIn("Vineeth", memory.user())

    def test_seed_skips_phone_numbers(self):
        with mock.patch("speaker.get_settings", return_value={"callMe": "9876543210"}), \
             mock.patch("notifier.get_prefs", return_value={"timezone": "UTC", "timezoneChosen": False}):
            self.assertEqual(memory.user(), "")

    def test_atomic_files(self):
        memory.remember("Likes tea")
        memory.set_user("Hello")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["MEMORY.md", "USER.md"])  # no .tmp left
        with mock.patch("memory.os.replace", side_effect=OSError("x")):
            self.assertFalse(memory.remember("Another one"))
        self.assertEqual(len(memory.all()), 1)


class BrainContext(unittest.TestCase):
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

    def prompts(self):
        return [json.loads(x)["body"]["prompt"] for x in self.log.read_text().splitlines()]

    def test_notice_prompt_has_remembered_fact_but_no_body(self):
        memory.remember("Priya Nair is the user's sister")
        Path(str(self.log) + ".ctl").write_text(json.dumps({"answer": json.dumps({"line": "Priya Nair is on WhatsApp."})}))
        with redirect_stdout(io.StringIO()):
            out = brain.run_now(brain.JOBS["notice"], {"kind": "whatsapp", "who": "Priya Nair", "callMe": "sir",
                                                        "_body_words": {"secretword"}})
        self.assertEqual(out, {"line": "Priya Nair is on WhatsApp."})
        p = self.prompts()[0]
        self.assertIn("What you know about the user:", p)
        self.assertIn("sister", p)
        self.assertNotIn("secretword", p)

    def test_no_memory_no_line(self):
        self.assertNotIn("What you know", brain_notice.prompt({"kind": "email", "who": "Ann"}, ""))
        self.assertNotIn("What you know", brain_tidy.prompt({"title": "buy milk"}, ""))
        self.assertIn("What you know about the user: likes tea", brain_tidy.prompt({"title": "buy milk"}, "likes tea"))

    def test_memory_failure_means_empty_context(self):
        with mock.patch("memory.context", side_effect=RuntimeError("boom")):
            self.assertEqual(brain._context({"a": "b"}), "")


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            raise unittest.SkipTest("fastapi not installed")
        if "db_server" not in sys.modules:
            os.environ["SAGE_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "api.db")
            os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
        import access_gate
        import db_server
        cls.db_server, cls.access_gate, cls.TestClient = db_server, access_gate, TestClient

    def setUp(self):
        for target, attr, value in ((self.access_gate, "enabled", False), (self.db_server, "API_SECRET", "")):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"SAGE_DB_PATH": str(Path(tempfile.mkdtemp()) / "t.db"), "SAGE_BRAIN": "1"})
        p.start()
        self.addCleanup(p.stop)
        self.c = self.TestClient(self.db_server.app)

    def test_routes(self):
        r = self.c.get("/api/brain/memory")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["enabled"], r.json()["facts"]), (True, []))
        self.assertEqual(self.c.post("/api/brain/memory", json={"fact": "Likes tea"}).status_code, 200)
        self.assertEqual(self.c.post("/api/brain/memory", json={"fact": "mail a@b.com"}).status_code, 400)
        self.assertEqual(self.c.put("/api/brain/memory/user", json={"text": "Call me sir"}).json()["user"], "Call me sir")
        self.assertEqual(self.c.put("/api/brain/memory/user", json={"text": "call 9876543210"}).status_code, 400)
        got = self.c.get("/api/brain/memory").json()
        self.assertEqual([f["text"] for f in got["facts"]], ["Likes tea"])
        self.assertEqual(self.c.delete("/api/brain/memory/7").status_code, 404)
        self.assertEqual(self.c.delete("/api/brain/memory/0").json()["facts"], [])


if __name__ == "__main__":
    unittest.main()
