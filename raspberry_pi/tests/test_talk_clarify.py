"""Sage Talk asks a short follow-up when the routing model is unsure (route "clarify").

    cd raspberry_pi && python -m unittest tests.test_talk_clarify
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
import talk_intent  # noqa: E402
import talk_session  # noqa: E402

setUpModule = more.setUpModule


def out(route="clarify", intent="none", what="", when="", ask=""):
    return {"content": json.dumps({"route": route, "intent": intent, "what": what, "when": when, "ask": ask})}


class Guard(unittest.TestCase):
    def test_clarify_parsed(self):
        got = talk_intent.check_route("call", json.loads(out(ask="Who should I remind you to call?")["content"]))
        self.assertEqual(got["route"], "clarify")
        self.assertEqual(got["ask"], "Who should I remind you to call?")

    def test_bad_question_is_unknown(self):
        for ask in ("Tell me more", "", "x" * 80 + "?", "What?" + " " * 3 + "ok"):
            self.assertIsNone(talk_intent.check_route("call", {"route": "clarify", "intent": "none", "what": "", "when": "", "ask": ask}), ask)

    def test_old_four_key_answer_still_valid(self):
        self.assertEqual(talk_intent.check_route("hi", {"route": "chat", "intent": "none", "what": "", "when": ""})["route"], "chat")

    def test_room_for_the_longest_answer(self):
        # what 80 + when 40 + the ask key: 70 tokens could cut the JSON off mid-string
        with mock.patch.object(talk_intent, "ai_first_enabled", return_value=True), \
             mock.patch.object(talk_intent.llama_helper, "talk_enabled", return_value=True), \
             mock.patch.object(talk_intent.llama_helper, "status", return_value="ready"), \
             mock.patch.object(talk_intent.llama_helper, "ask", return_value=out(route="chat")) as ask:
            talk_intent.route("hi there")
        self.assertGreaterEqual(ask.call_args[0][0]["n_predict"], 90)

    def test_prompt_and_grammar(self):
        self.assertIn('\\"ask\\"', talk_intent.ROUTE_GRAMMAR)
        self.assertIn("clarify", talk_intent.ROUTE_GRAMMAR)
        self.assertIn("use clarify and ask one short question", talk_intent._route_prompt("x"))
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
        replies = [out(ask="3 in the morning or afternoon?"), out("command", "remind", "call the bank", "3 pm")]
        with mock.patch("llama_helper.ask", side_effect=replies) as ask:
            u = self.understand("book it for 3")
            self.assertEqual(u["say"], "3 in the morning or afternoon?")
            self.assertEqual(u["tier"], "read")
            self.assertEqual(u["ask"], {"kind": "clarify", "say": u["say"], "options": []})
            self.assertEqual(talk_session.get("default")["question"]["text"], "book it for 3")
            u2 = self.understand("afternoon")
        self.assertIn("book it for 3 — afternoon", ask.call_args_list[1].kwargs["prompt"] if "prompt" in ask.call_args_list[1].kwargs else ask.call_args_list[1].args[0]["prompt"])
        self.assertNotIn("ask", u2)
        self.assertIsNone((talk_session.get("default") or {}).get("question"))

    def test_two_round_cap(self):
        always = mock.patch("llama_helper.ask", return_value=out(ask="Which one?"))
        with always as ask:
            u1 = self.understand("move it")
            u2 = self.understand("the gym one")
            u3 = self.understand("tomorrow")
        self.assertEqual(u1["ask"]["kind"], "clarify")
        self.assertEqual(u2["ask"]["kind"], "clarify")
        self.assertNotIn("ask", u3)                       # third time: the rules decide
        self.assertEqual(ask.call_count, 3)
        self.assertEqual(talk_session.get("default")["question"]["round"] if (talk_session.get("default") or {}).get("question") else 0, 0)

    def test_bad_question_falls_back_to_rules(self):
        with mock.patch("llama_helper.ask", return_value=out(ask="no question mark")):
            u = self.understand("add buy eggs")
        self.assertNotIn("ask", u)

    def test_kill_switches(self):
        for var in ("SAGE_TALK_CHAT", "SAGE_TALK_AI_FIRST"):
            with mock.patch.dict(os.environ, {var: "0"}), mock.patch("llama_helper.ask", return_value=out(ask="Which one?")) as ask:
                u = self.understand("move it")
            self.assertNotIn("ask", u, var)
            self.assertFalse([c for c in ask.call_args_list if "clarify" in str(c)], var)      # the routing prompt is never sent

    def test_delete_words_never_reach_model(self):
        with mock.patch("llama_helper.ask", return_value=out(ask="Which one?")) as ask:
            self.understand("delete everything")
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
