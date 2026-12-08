"""Sage Talk's small-model gate: llama_helper (the localhost llama-server) and talk_gate (the three
tiny questions), against a fake llama-server. The real model is not used here. Nothing leaves 127.0.0.1.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import llama_helper  # noqa: E402
import talk_gate  # noqa: E402

HERE = Path(__file__).resolve().parent


class GateBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(llama_helper, "on_ready", [])     # no Talk priming request in these counts
        p.start()
        self.addCleanup(p.stop)
        d = Path(tempfile.mkdtemp())
        self.log = d / "requests.jsonl"
        (d / "model.gguf").write_bytes(b"x")
        env = {"SAGE_TALK_LLM": "1", "SAGE_TALK_LLM_MODEL": str(d / "model.gguf"),
               "SAGE_TALK_LLAMA_SERVER": str(HERE / "fake_llama_server.py"), "FAKE_LLAMA_LOG": str(self.log),
               "SAGE_TALK_LLM_TIMEOUT_S": "6", "SAGE_TALK_LLM_LOAD_S": "20", "SAGE_TALK_MIN_FREE_MB_LLM": "1200"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        free = mock.patch.object(llama_helper.local_stt, "free_mb", return_value=3000)
        free.start()
        self.addCleanup(free.stop)
        llama_helper.reset()
        self.addCleanup(llama_helper.reset)

    def fake(self, **ctl):
        Path(str(self.log) + ".ctl").write_text(json.dumps(ctl))

    def requests(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def ready(self):
        self.assertEqual(llama_helper.start(), "ready")


class Helper(GateBase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLM": ""}):
            self.assertEqual(llama_helper.status(), "off")
            self.assertEqual(llama_helper.start(), "off")
            self.assertIsNone(llama_helper.ask({"prompt": "x"}))
            self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.assertEqual(self.requests(), [])

    def test_missing_model_or_binary(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLM_MODEL": "/nonexistent/m.gguf"}):
            self.assertEqual(llama_helper.status(), "missing")
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLAMA_SERVER": "/nonexistent/llama-server"}):
            self.assertEqual(llama_helper.status(), "missing")

    def test_starts_localhost_only_with_a_token_and_small_context(self):
        self.ready()
        talk_gate.confirm_intent("buy milk", "add")
        argv = self.requests()[0]["argv"]
        self.assertEqual(argv[argv.index("--host") + 1], "127.0.0.1")
        self.assertEqual((argv[argv.index("-c") + 1], argv[argv.index("-t") + 1]), ("2048", "3"))
        key = self.requests()[0]["env_key"]                         # LLAMA_API_KEY in the server's environment
        self.assertGreater(len(key), 20)
        self.assertNotIn("--api-key", argv)                         # ps must not show the token
        self.assertFalse(any(key in a for a in argv))
        self.assertEqual(self.requests()[0]["auth"], "Bearer " + key)

    def test_warm_starts_it_in_the_background(self):
        llama_helper.warm()
        for _ in range(100):
            if llama_helper.status() == "ready":
                break
            import time
            time.sleep(0.1)
        self.assertEqual(llama_helper.status(), "ready")

    def test_a_cold_question_answers_none_and_starts_it(self):
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        for _ in range(100):
            if llama_helper.status() == "ready":
                break
            import time
            time.sleep(0.1)
        self.assertEqual(llama_helper.status(), "ready")
        self.assertEqual(talk_gate.confirm_intent("buy milk", "add"), True)

    def test_refuses_to_start_when_memory_is_low(self):
        with mock.patch.object(llama_helper.local_stt, "free_mb", return_value=900):
            self.assertEqual(llama_helper.start(), "low_memory")
            self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.assertEqual(self.requests(), [])

    def test_refuses_to_start_while_a_post_or_reel_is_drawn(self):
        with mock.patch.object(llama_helper, "render_busy", return_value=True):
            self.assertEqual(llama_helper.start(), "busy")

    def test_render_busy_reads_the_shared_post_and_reel_lock(self):
        import asyncio
        import types
        lock = asyncio.Lock()
        with mock.patch.dict(sys.modules, {"posts": types.SimpleNamespace(_lock=lock)}):
            self.assertFalse(llama_helper.render_busy())
            asyncio.run(lock.acquire())
            self.assertTrue(llama_helper.render_busy())

    def test_idle_stop(self):
        self.ready()
        self.assertFalse(llama_helper.stop_if_idle())
        self.assertTrue(llama_helper.stop_if_idle(llama_helper._now() + 1801))   # idle default is 30 min
        self.assertEqual(llama_helper.status(), "off")

    def test_circuit_breaker_two_failures_skip_for_a_minute(self):
        self.ready()
        self.fake(sleep=1)
        os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "0.2"
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.assertEqual(llama_helper.status(), "ready")           # one failure is tolerated
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.assertEqual(llama_helper.status(), "failed")
        self.assertEqual(llama_helper.start(), "failed")           # skipped, not started
        now = llama_helper._now()
        with mock.patch.object(llama_helper, "_now", return_value=now + 61):
            self.fake()
            os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "6"
            self.assertEqual(llama_helper.start(), "ready")

    def test_a_success_resets_the_failure_count(self):
        self.ready()
        self.fake(sleep=1)
        os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "0.2"
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.fake()
        os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "6"
        self.assertTrue(talk_gate.confirm_intent("buy milk", "add"))
        self.fake(sleep=1)
        os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "0.2"
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.assertEqual(llama_helper.status(), "ready")


class Gate(GateBase):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_request_shape_is_grammar_limited_and_small(self):
        talk_gate.pick_one("mark call done", ["Call mom", "Call dentist"])
        talk_gate.am_pm("tea at 5", "05:00")
        talk_gate.confirm_intent("buy milk", "add")
        pick, ampm, yesno = [r["body"] for r in self.requests()]
        for b in (pick, ampm, yesno):
            self.assertEqual((b["temperature"], b["n_predict"]), (0, 4))
            self.assertGreaterEqual(b["n_probs"], 1)
            self.assertLess(len(b["prompt"]), 450)                  # well under 100 tokens
        self.assertEqual(pick["grammar"], "root ::= [0-2]")
        self.assertEqual(ampm["grammar"], 'root ::= "am" | "pm"')
        self.assertEqual(yesno["grammar"], 'root ::= "yes" | "no"')
        self.assertIn("1. Call mom", pick["prompt"])

    def test_answers_when_sure(self):
        self.fake(answer="no")
        self.assertIs(talk_gate.confirm_intent("hello", "remind"), False)
        self.fake(answer="2")
        self.assertEqual(talk_gate.pick_one("x", ["a", "b"]), 2)
        self.fake(answer="0")
        self.assertEqual(talk_gate.pick_one("x", ["a", "b"]), 0)
        self.fake(answer="pm")
        self.assertEqual(talk_gate.am_pm("tea at 5", "05:00"), "pm")

    def test_under_80_percent_is_unsure(self):
        self.fake(prob=0.79)
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.fake(prob=0.8)
        self.assertTrue(talk_gate.confirm_intent("buy milk", "add"))

    def test_a_pick_outside_the_candidates_is_unsure(self):
        self.fake(answer="3")
        self.assertIsNone(talk_gate.pick_one("x", ["a", "b"]))

    def test_old_shape_is_unsure(self):
        # `probs`/`prob` are post-grammar (~1.0 whatever the model thought): never trusted
        old = {"content": "yes", "completion_probabilities": [{"content": "yes", "probs": [{"tok_str": "yes", "prob": 1.0}]}]}
        self.assertIsNone(talk_gate._probability(old))
        self.assertIsNone(talk_gate._probability({"content": "yes", "completion_probabilities": [{"prob": 1.0}]}))
        self.assertIsNone(talk_gate._probability({"content": "yes"}))
        with mock.patch.object(llama_helper, "ask", return_value=old):
            self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))

    def test_new_shape_raw_probability(self):
        self.fake(prob=0.5)
        self.assertIsNone(talk_gate.confirm_intent("buy milk", "add"))
        self.fake(prob=0.95)
        self.assertTrue(talk_gate.confirm_intent("buy milk", "add"))
        self.assertAlmostEqual(talk_gate._probability({"completion_probabilities": [{"logprob": math.log(0.9)}]}), 0.9)

    def test_timeout_is_none(self):
        self.fake(sleep=1)
        os.environ["SAGE_TALK_LLM_TIMEOUT_S"] = "0.2"
        self.assertIsNone(talk_gate.am_pm("tea at 5", "05:00"))


class Cases(unittest.TestCase):
    def test_labelled_questions_have_the_right_shape(self):
        data = json.loads((HERE / "data" / "talk_gate_cases.json").read_text())
        for kind in ("confirm_intent", "pick_one", "am_pm"):
            self.assertGreaterEqual(len(data[kind]), 20, kind)
        for c in data["confirm_intent"]:
            self.assertTrue(c["text"] and c["intent"] and c["expect"] in ("yes", "no"))
        for c in data["pick_one"]:
            self.assertTrue(2 <= len(c["options"]) <= 3 and 0 <= c["expect"] <= len(c["options"]))
        for c in data["am_pm"]:
            self.assertRegex(c["time"], r"^\d\d:\d\d$")
            self.assertIn(c["expect"], ("am", "pm"))


if __name__ == "__main__":
    unittest.main()
