"""Sage Talk asks a short follow-up when the routing model is unsure (route "clarify").

    cd raspberry_pi && python -m unittest tests.test_talk_clarify
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_talk_more_commands as more  # noqa: E402
import talk_intent  # noqa: E402
import talk_session  # noqa: E402

setUpModule = more.setUpModule


from test_talk_ai_first import fake_model, turn  # noqa: E402


def out(route="clarify", intent="none", what="", when="", ask=""):
    return turn(route, intent, what, when, ask)


def kinds(ask):
    """The calls that asked the model what kind a line is (one per routed line)."""
    return [c for c in ask.call_args_list if c.args[0]["prompt"].split("<|eot_id|>")[0].endswith("What kind is it?")]


class Guard(unittest.TestCase):
    def test_clarify_parsed(self):
        got = talk_intent.check_route("call", {"route": "clarify", "intent": "none", "what": "", "when": "", "ask": "Who should I remind you to call?"})
        self.assertEqual(got["route"], "clarify")
        self.assertEqual(got["ask"], "Who should I remind you to call?")

    def test_bad_question_is_unknown(self):
        for ask in ("Tell me more", "", "x" * 80 + "?", "What?" + " " * 3 + "ok"):
            self.assertIsNone(talk_intent.check_route("call", {"route": "clarify", "intent": "none", "what": "", "when": "", "ask": ask}), ask)

    def test_old_four_key_answer_still_valid(self):
        self.assertEqual(talk_intent.check_route("hi", {"route": "chat", "intent": "none", "what": "", "when": ""})["route"], "chat")

    def test_prompt_and_grammar(self):
        self.assertIn('"unclear"', talk_intent._GRAMMARS["kind"])
        self.assertTrue(talk_intent._route_prompt("x", "ask").split("<|eot_id|>")[0].endswith("What should I ask them?"))
        self.assertIn("ask: for unclear, one short question back", talk_intent._route_prompt("x"))
        self.assertGreaterEqual(len(talk_intent._CLARIFY_SHOTS), 5)


class Clarify(more.Base):
    def setUp(self):
        super().setUp()
        talk_session._sessions.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)
        os.environ.pop("SAGE_TALK_AI_FIRST", None)
        for p in (mock.patch("llama_helper.talk_enabled", return_value=True), mock.patch("llama_helper.status", return_value="ready")):
            p.start()
            self.addCleanup(p.stop)

    def test_question_asked_answer_combined_and_routed(self):
        with fake_model(out(ask="3 in the morning or afternoon?"), out("command", "remind", "call the bank", "3 pm")) as ask:
            u = self.understand("book it for 3")
            self.assertEqual(u["say"], "3 in the morning or afternoon?")
            self.assertEqual(u["tier"], "read")
            self.assertEqual(u["ask"], {"kind": "clarify", "say": u["say"], "options": []})
            self.assertEqual(talk_session.get("default")["question"]["text"], "book it for 3")
            u2 = self.understand("afternoon")
        self.assertIn("book it for 3 — afternoon", kinds(ask)[1].args[0]["prompt"])
        self.assertNotIn("ask", u2)
        self.assertIsNone((talk_session.get("default") or {}).get("question"))

    def test_two_round_cap(self):
        always = fake_model(out(ask="Which one?"))
        with always as ask:
            u1 = self.understand("move it")
            u2 = self.understand("the gym one")
            u3 = self.understand("tomorrow")
        self.assertEqual(u1["ask"]["kind"], "clarify")
        self.assertEqual(u2["ask"]["kind"], "clarify")
        self.assertNotIn("ask", u3)                       # third time: the rules decide
        self.assertEqual(len(kinds(ask)), 3)
        self.assertEqual(talk_session.get("default")["question"]["round"] if (talk_session.get("default") or {}).get("question") else 0, 0)

    def test_bad_question_falls_back_to_rules(self):
        with fake_model(out(ask="no question mark")):
            u = self.understand("add buy eggs")
        self.assertNotIn("ask", u)

    def test_kill_switches(self):
        for var in ("SAGE_TALK_CHAT", "SAGE_TALK_AI_FIRST"):
            with mock.patch.dict(os.environ, {var: "0"}), fake_model(out(ask="Which one?")) as ask:
                u = self.understand("move it")
            self.assertNotIn("ask", u, var)
            self.assertFalse(kinds(ask), var)      # the routing prompt is never sent

    def test_delete_words_never_reach_model(self):
        with fake_model(out(ask="Which one?")) as ask:
            self.understand("delete everything")
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
