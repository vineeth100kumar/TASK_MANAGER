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


if __name__ == "__main__":
    unittest.main()
