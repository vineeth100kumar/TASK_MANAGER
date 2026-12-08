"""brain.py and brain_guard.py: the guarded background worker, against a fake llama-server and mocks.

    cd raspberry_pi && python -m unittest tests.test_brain
"""

import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import brain  # noqa: E402
import brain_guard  # noqa: E402
import llama_helper  # noqa: E402

HERE = Path(__file__).resolve().parent


class Base(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.db = d / "t.db"
        p = mock.patch.dict(os.environ, {"SAGE_BRAIN": "1", "SAGE_DB_PATH": str(self.db), "SAGE_TALK_LLM": ""})
        p.start()
        self.addCleanup(p.stop)
        self.applied, self.fell = [], []
        self.fell_evt, self.applied_evt = threading.Event(), threading.Event()
        self.job = brain.Job(
            prompt=lambda f, s: "p", grammar="g", keys=("a",), n_predict=8, timeout_s=3.0,
            check=lambda f, o: (True, ""), apply=self._apply, fallback=self._fallback)
        brain.JOBS["t"] = self.job
        self.addCleanup(brain.JOBS.pop, "t", None)

    def _apply(self, f, o):
        self.applied.append(o)
        self.applied_evt.set()

    def _fallback(self, f):
        self.fell.append(f)
        self.fell_evt.set()

    def answer(self, content):
        return mock.patch.object(llama_helper, "ask", return_value=None if content is None else {"content": content})

    def rows(self):
        c = sqlite3.connect(self.db)
        try:
            return c.execute("SELECT job, ok, reason FROM brain_log ORDER BY rowid").fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            c.close()

    def submit_and_wait(self, evt):
        out = io.StringIO()
        before = len(self.rows())
        with redirect_stdout(out):
            brain.submit(self.job, {"x": 1})
            self.assertTrue(evt.wait(5))
            for _ in range(100):
                if len(self.rows()) > before:
                    break
                threading.Event().wait(0.05)
        return out.getvalue()


class Worker(Base):
    def test_off_is_noop(self):
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": "0"}), mock.patch.object(llama_helper, "ask") as ask:
            brain.submit(self.job, {})
            self.assertIsNone(brain.run_now(self.job, {}))
            ask.assert_not_called()
        self.assertEqual((self.applied, self.fell), ([], []))
        self.assertFalse(self.db.exists())

    def test_unknown_job_is_noop(self):
        other = brain.Job(self.job.prompt, "g", ("a",), 8, 1.0, self.job.check, self._apply, self._fallback)
        with mock.patch.object(llama_helper, "ask") as ask:
            brain.submit(other, {})
            ask.assert_not_called()

    def test_bad_outputs_fall_back(self):
        for content, reason in (("not json", "bad_json"), ('{"b": "x"}', "keys"), ('{"a": "see http://x.io"}', "url"),
                                ('{"a": "' + "x" * 201 + '"}', "too_long"), ('["a"]', "not_object"), (None, "no_answer")):
            with self.subTest(content=content):
                self.fell_evt.clear()
                with self.answer(content):
                    out = self.submit_and_wait(self.fell_evt)
                self.assertIn(f"brain: fallback t {reason}", out)
                self.assertEqual(self.applied, [])
                self.assertEqual(self.rows()[-1], ("t", 0, reason))

    def test_job_check_failure_falls_back(self):
        self.job.check = lambda f, o: (False, "nope")
        with self.answer('{"a": "ok"}'):
            out = self.submit_and_wait(self.fell_evt)
        self.assertIn("brain: fallback t nope", out)

    def test_good_output_applies(self):
        with self.answer('{"a": "fine"}') as ask:
            self.submit_and_wait(self.applied_evt)
        self.assertEqual(self.applied, [{"a": "fine"}])
        self.assertEqual(self.fell, [])
        self.assertEqual(self.rows(), [("t", 1, "ok")])
        sent = ask.call_args[0][0]
        self.assertEqual((sent["prompt"], sent["grammar"], sent["n_predict"], sent["temperature"]), ("p", "g", 8, 0.2))

    def test_queue_full_drops(self):
        stuck = threading.Thread(target=threading.Event().wait, args=(5,), daemon=True)
        stuck.start()                                   # a "worker" that never takes anything
        out = io.StringIO()
        with mock.patch.object(brain, "_worker", stuck), mock.patch.object(brain, "_q", brain.queue.Queue(maxsize=2)), \
                redirect_stdout(out):
            for _ in range(4):
                brain.submit(self.job, {})
        self.assertEqual(out.getvalue().count("brain: dropped t"), 2)

    def test_log_capped(self):
        with mock.patch.object(brain, "KEEP_LOG", 3):
            for i in range(6):
                brain._log("t", i, True, "ok")
        self.assertEqual(len(self.rows()), 3)
        c = sqlite3.connect(self.db)
        self.assertEqual([r[0] for r in c.execute("SELECT ms FROM brain_log ORDER BY rowid")], [3, 4, 5])
        c.close()

    def test_job_timeout_is_passed_to_ask(self):
        self.job.timeout_s = 0.2
        with mock.patch.object(llama_helper, "ask", return_value=None) as ask:
            out = self.submit_and_wait(self.fell_evt)
        self.assertEqual(ask.call_args.kwargs["timeout"], 0.2)
        self.assertIn("brain: fallback t no_answer", out)


class RunNow(Base):
    def test_returns_parsed_or_none(self):
        with self.answer('{"a": "yes"}'):
            self.assertEqual(brain.run_now(self.job, {}), {"a": "yes"})
        with self.answer("junk"), redirect_stdout(io.StringIO()):
            self.assertIsNone(brain.run_now(self.job, {}))
        with self.answer(None), redirect_stdout(io.StringIO()):
            self.assertIsNone(brain.run_now(self.job, {}))
        self.assertEqual((self.applied, self.fell), ([], []))

    def test_n_probs_job_asks_for_them_and_check_sees_them(self):
        seen = []
        self.job.n_probs = 5
        self.job.check = lambda f, o: (seen.append(f.get("_probs")) or True, "")
        probs = [{"token": "x", "logprob": -0.1}]
        with mock.patch.object(llama_helper, "ask", return_value={"content": '{"a": "1"}', "completion_probabilities": probs}) as ask:
            brain.run_now(self.job, {"x": 1})
        self.assertEqual(ask.call_args.args[0]["n_probs"], 5)
        self.assertEqual(seen, [probs])
        with self.answer('{"a": "1"}') as ask:               # other jobs: no n_probs, no _probs
            self.job.n_probs = 0
            brain.run_now(self.job, {})
        self.assertNotIn("n_probs", ask.call_args.args[0])


class Guard(Base):
    def test_ok(self):
        self.assertEqual(brain_guard.check(self.job, {}, '{"a": "hi"}'), (True, "ok", {"a": "hi"}))


class Helper(unittest.TestCase):
    def test_enabled_with_brain(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLM": "", "SAGE_BRAIN": ""}):
            self.assertFalse(llama_helper.enabled())
        for v in ("1", "true", "yes", "on"):
            with mock.patch.dict(os.environ, {"SAGE_TALK_LLM": "", "SAGE_BRAIN": v}):
                self.assertTrue(llama_helper.enabled())
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLM": "", "SAGE_BRAIN": "0"}):
            self.assertFalse(llama_helper.enabled())

    def test_ctx_from_env_reaches_server(self):
        d = Path(tempfile.mkdtemp())
        log = d / "req.jsonl"
        (d / "m.gguf").write_bytes(b"x")
        env = {"SAGE_BRAIN": "1", "SAGE_LLM_CTX": "1024", "SAGE_TALK_LLM_MODEL": str(d / "m.gguf"),
               "SAGE_TALK_LLAMA_SERVER": str(HERE / "fake_llama_server.py"), "FAKE_LLAMA_LOG": str(log),
               "SAGE_TALK_LLM_LOAD_S": "20", "SAGE_TALK_MIN_FREE_MB_LLM": "1200"}
        with mock.patch.dict(os.environ, env), mock.patch.object(llama_helper.local_stt, "free_mb", return_value=3000):
            llama_helper.reset()
            self.addCleanup(llama_helper.reset)
            self.assertEqual(llama_helper.start(), "ready")
            self.assertIsNotNone(llama_helper.ask({"prompt": "x"}))
        argv = json.loads(log.read_text().splitlines()[0])["argv"]
        self.assertEqual(argv[argv.index("-c") + 1], "1024")


if __name__ == "__main__":
    unittest.main()
