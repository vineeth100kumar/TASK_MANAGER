"""Sage Talk's sign-in token (talk_api.py): made with a password session, and
good for /api/talk/* and /api/voice/transcribe only.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

db_server = access_gate = talk_api = None
PASSWORD = "1234"


class TalkTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global db_server, access_gate, talk_api
        if "db_server" not in sys.modules:
            os.environ["SAGE_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "talk.db")
            os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
        import access_gate as _ag
        import talk_api as _ta
        import db_server as _db
        access_gate, talk_api, db_server = _ag, _ta, _db

    def setUp(self):
        stored = access_gate.hash_password(PASSWORD, iterations=1000)
        for target, attr, value in ((access_gate, "PASSWORD_HASH", stored), (access_gate, "enabled", True),
                                    (access_gate, "ASK_EVERY_OPEN", False), (db_server, "API_SECRET", "")):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        talk_api._failures.clear()
        for t in talk_api.listing():
            talk_api.revoke(t["id"])
        self.anon = TestClient(db_server.app, follow_redirects=False)
        self.me = TestClient(db_server.app, follow_redirects=False)
        self.me.post("/login", data={"password": PASSWORD, "next": "/"})

    def make(self, label="iPhone"):
        r = self.me.post("/api/talk/token", json={"label": label})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def talk(self, token):
        return {"X-Talk-Token": token}

    def test_creating_needs_a_password_session(self):
        self.assertEqual(self.anon.post("/api/talk/token", json={}).status_code, 401)
        made = self.make()
        self.assertEqual(made["label"], "iPhone")
        self.assertGreaterEqual(len(made["token"]), 40)

    def test_only_the_hash_is_stored(self):
        made = self.make()
        import sqlite3
        rows = sqlite3.connect(talk_api.DB_PATH).execute("SELECT * FROM talk_tokens").fetchall()
        self.assertNotIn(made["token"], str(rows))
        self.assertIn(talk_api._hash(made["token"]), str(rows))
        self.assertNotIn("talk_tokens", db_server.SYNC_TABLES)

    def test_a_token_opens_status_and_transcribe(self):
        token = self.make()["token"]
        self.assertEqual(self.anon.get("/api/talk/status").status_code, 401)
        self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk(token)).json()["ok"], True)
        with mock.patch("voice_stt.transcribe", new=mock.AsyncMock(return_value="hello")):
            r = self.anon.post("/api/voice/transcribe", content=b"RIFF", headers=self.talk(token))
        self.assertEqual(r.json()["text"], "hello")

    def test_warm_and_model_status_are_open_to_the_token_and_the_password(self):
        token = self.make()["token"]
        with mock.patch.dict("os.environ", {"SAGE_TALK_LLM": ""}), \
                mock.patch("local_stt.warm") as stt:
            self.assertEqual(self.anon.post("/api/talk/warm").status_code, 401)
            r = self.anon.post("/api/talk/warm", headers=self.talk(token))
            self.assertEqual((r.status_code, r.json()["llm"], r.json()["enabled"]), (200, "off", False))
            stt.assert_called_once()                      # Whisper first; the helper stays off
            r = self.me.get("/api/talk/llm-status")
            self.assertEqual((r.status_code, r.json()["llm"]), (200, "off"))

    def test_a_token_opens_nothing_else(self):
        token = self.make()["token"]
        for method, path in (("get", "/api/sync/all"), ("get", "/api/items"), ("post", "/api/voice/command"),
                             ("get", "/api/talk/tokens"), ("post", "/api/talk/token"), ("delete", "/api/talk/tokens/x"),
                             ("get", "/api/settings/api-secret"), ("get", "/notes")):
            r = getattr(self.anon, method)(path, headers=self.talk(token))
            self.assertIn(r.status_code, (401, 303), path)

    def test_the_token_does_not_pass_where_an_api_key_is_needed(self):
        token = self.make()["token"]
        with mock.patch.object(db_server, "API_SECRET", "k" * 20), mock.patch.object(access_gate, "enabled", False):
            self.assertEqual(self.anon.get("/api/sync/all", headers=self.talk(token)).status_code, 401)
            self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk(token)).status_code, 200)

    def test_revoking_ends_the_token(self):
        made = self.make()
        self.assertEqual(self.me.get("/api/talk/tokens").json()["tokens"][0]["id"], made["id"])
        self.assertEqual(self.anon.delete(f"/api/talk/tokens/{made['id']}").status_code, 401)
        self.assertEqual(self.me.delete(f"/api/talk/tokens/{made['id']}").status_code, 200)
        self.assertEqual(self.me.delete(f"/api/talk/tokens/{made['id']}").status_code, 404)
        self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk(made["token"])).status_code, 401)

    def test_wrong_tokens_are_rationed(self):
        token = self.make()["token"]
        for _ in range(access_gate.PER_IP_LIMIT):
            self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk("wrong")).status_code, 401)
        # Locked out: even the right token waits.
        self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk(token)).status_code, 401)
        talk_api._failures.clear()
        self.assertEqual(self.anon.get("/api/talk/status", headers=self.talk(token)).status_code, 200)

    def test_wrong_talk_tries_do_not_lock_the_password(self):
        for _ in range(access_gate.PER_IP_LIMIT + 1):
            self.anon.get("/api/talk/status", headers=self.talk("wrong"))
        self.assertEqual(access_gate.locked_for("testclient"), 0)

    def test_a_wrong_or_revoked_token_gets_nothing_from_talk_routes(self):
        made = self.make()
        for path in ("/api/talk/status", "/api/talk/llm-status"):
            self.assertEqual(self.anon.get(path, headers=self.talk("not-a-token")).status_code, 401)
        self.assertEqual(self.anon.post("/api/talk/understand", json={"text": "buy milk"}, headers=self.talk("not-a-token")).status_code, 401)
        self.me.delete(f"/api/talk/tokens/{made['id']}")
        talk_api._failures.clear()
        self.assertEqual(self.anon.post("/api/talk/commit", json={"id": "x"}, headers=self.talk(made["token"])).status_code, 401)

    def test_a_talk_clip_over_the_limits_is_refused_before_the_speech_model(self):
        token = self.make()["token"]
        big = {**self.talk(token), "X-Audio-Seconds": "5"}
        with mock.patch("voice_stt.transcribe", new=mock.AsyncMock(return_value="hello")) as stt:
            r = self.anon.post("/api/voice/transcribe", content=b"R" * (talk_api.MAX_CLIP_BYTES + 1), headers=big)
            self.assertEqual(r.status_code, 413)
            r = self.anon.post("/api/voice/transcribe", content=b"RIFF",
                               headers={**self.talk(token), "X-Audio-Seconds": str(talk_api.MAX_CLIP_SECONDS + 1)})
            self.assertEqual(r.status_code, 413)
            stt.assert_not_called()
            r = self.anon.post("/api/voice/transcribe", content=b"RIFF", headers={**self.talk(token), "X-Audio-Seconds": "20"})
            self.assertEqual(r.json()["text"], "hello")

    def test_talk_clips_are_rate_limited_per_token(self):
        a, b = self.make()["token"], self.make()["token"]
        talk_api._clips.clear()
        self.addCleanup(talk_api._clips.clear)
        with mock.patch("voice_stt.transcribe", new=mock.AsyncMock(return_value="hi")):
            codes = [self.anon.post("/api/voice/transcribe", content=b"RIFF", headers=self.talk(a)).status_code
                     for _ in range(talk_api.MAX_CLIPS_PER_MIN + 2)]
            other = self.anon.post("/api/voice/transcribe", content=b"RIFF", headers=self.talk(b)).status_code
        self.assertEqual(codes[:talk_api.MAX_CLIPS_PER_MIN], [200] * talk_api.MAX_CLIPS_PER_MIN)
        self.assertEqual(codes[talk_api.MAX_CLIPS_PER_MIN:], [429, 429])
        self.assertEqual(other, 200)          # another token has its own allowance

    def test_the_clip_table_stays_bounded(self):
        talk_api._clips.clear()
        self.addCleanup(talk_api._clips.clear)
        for i in range(talk_api.MAX_CLIP_TOKENS + 20):
            req = mock.Mock(headers={"content-length": "4", talk_api.HEADER: f"t{i}"})
            self.assertIsNone(talk_api.clip_refusal(req))
        self.assertLessEqual(len(talk_api._clips), talk_api.MAX_CLIP_TOKENS)

    def test_a_talk_clip_must_state_its_size_and_cannot_lie_about_it(self):
        token = self.make()["token"]
        talk_api._clips.clear()
        self.addCleanup(talk_api._clips.clear)
        with mock.patch("voice_stt.transcribe", new=mock.AsyncMock(return_value="hello")) as stt:
            def chunks():                                   # no Content-Length: sent chunked
                yield b"R" * 1000
            r = self.anon.post("/api/voice/transcribe", content=chunks(), headers=self.talk(token))
            self.assertEqual(r.status_code, 411)
            # A small Content-Length in front of a big body is cut off at the cap, whatever the header says.
            with mock.patch.object(talk_api, "MAX_CLIP_BYTES", 2000):
                import asyncio
                req = mock.Mock()

                async def stream():
                    for _ in range(10):
                        yield b"R" * 500
                req.stream = stream
                with self.assertRaises(talk_api.ClipTooBig):
                    asyncio.run(talk_api.read_clip(req))
            stt.assert_not_called()
            r = self.anon.post("/api/voice/transcribe", content=b"RIFF" * 1000, headers={**self.talk(token), "X-Audio-Seconds": "5"})
            self.assertEqual(r.json()["text"], "hello")
            r = self.anon.post("/api/voice/transcribe", content=b"RIFF", headers={**self.talk(token), "X-Audio-Seconds": "nan"})
            self.assertEqual(r.status_code, 413)

    def test_the_page_opens_without_the_password(self):
        for path in ("/talk/", "/talk.webmanifest", "/talk-192.png", "/talk-512.png"):
            self.assertNotEqual(self.anon.get(path).status_code, 303, path)
        self.assertEqual(self.anon.get("/").status_code, 303)
        self.assertEqual(access_gate.safe_next("/talk/"), "/talk/")

    def test_the_page_is_whole_every_time_even_when_asking_on_every_open(self):
        if not (db_server.DIST_DIR / "talk" / "index.html").is_file():
            self.skipTest("needs the built web app")
        with mock.patch.object(access_gate, "ASK_EVERY_OPEN", True):
            for _ in range(2):
                page = self.me.get("/talk/", headers={"Sec-Fetch-Dest": "document"})
                self.assertEqual(page.status_code, 200)
                self.assertIn("Sage Talk", page.text)
            self.assertEqual(self.anon.get("/talk.webmanifest").status_code, 200)

    def test_odd_paths_are_not_opened_by_a_token(self):
        token = self.make()["token"]
        for path in ("/api/talk/../sync/all", "/api/talk/%2e%2e/sync/all", "/api/talk/status%2f", "/api/talk//status",
                     "/api/talk/..\\x", "/api/voice/transcribe-x", "/api/voice/transcribe/", "/api/voice/%74ranscribe"):
            self.assertFalse(talk_api.allows(path), path)
            r = self.anon.get(path, headers=self.talk(token))
            self.assertIn(r.status_code, (401, 303, 404), path)
            self.assertNotEqual(r.status_code, 200, path)

    def test_head_and_options_with_a_token_stay_on_allowed_paths(self):
        token = self.make()["token"]
        for method in ("head", "options", "put", "patch"):
            r = getattr(self.anon, method)("/api/sync/all", headers=self.talk(token))
            self.assertNotEqual(r.status_code, 200, method)
            self.assertNotIn(r.headers.get("access-control-allow-origin"), ("*",), method)
        self.assertEqual(self.anon.head("/api/sync/all", headers=self.talk(token)).status_code, 401)

    def test_assets_open_without_login_but_not_by_traversal(self):
        self.assertTrue(db_server.open_asset("GET", "/assets/app.js"))
        self.assertTrue(db_server.open_asset("HEAD", "/assets/app.js"))
        self.assertFalse(db_server.open_asset("POST", "/assets/app.js"))
        for path in ("/assets/../index.html", "/assets/%2e%2e/index.html", "/assets\\x", "/assets/a%2fb", "/assetsx/a.js", "/x/../assets/a.js"):
            self.assertFalse(db_server.open_asset("GET", path), path)
        self.assertEqual(self.anon.get("/assets/../index.html").status_code, 303)
        self.assertEqual(self.anon.get("/assets/%2e%2e/index.html").status_code, 303)

    def test_the_live_stream_does_not_take_a_talk_token(self):
        token = self.make()["token"]
        self.assertFalse(talk_api.allows("/ws"))
        from starlette.websockets import WebSocketDisconnect
        with self.anon.websocket_connect("/ws", headers=self.talk(token)) as ws:
            with self.assertRaises(WebSocketDisconnect) as ctx:
                ws.receive_text()
        self.assertEqual(ctx.exception.code, 4401)

    def test_failures_are_capped_and_cleaned(self):
        import time
        talk_api._failures.clear()
        for i in range(talk_api.MAX_TRACKED + 50):
            talk_api._failures[f"ip{i}"] = __import__("collections").deque([time.time()])
        talk_api._failures["old"] = __import__("collections").deque([0.0])
        talk_api._prune(time.time())
        self.assertLess(len(talk_api._failures), talk_api.MAX_TRACKED)
        self.assertNotIn("old", talk_api._failures)


if __name__ == "__main__":
    unittest.main()
