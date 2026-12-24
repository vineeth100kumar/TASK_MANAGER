import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_api
import diagnostics
import logstore
from redact import redact

KEY = "spak_ABCdef123456"
CMD = f"soloist --device-name Sage --api-key {KEY} --ws 127.0.0.1:1"


class RedactionTest(unittest.TestCase):
    def test_secret_shapes(self):
        for text in (CMD, f"key {KEY}", "gsk_abc123", "GET /x?apikey=abc123&s=1",
                     "Authorization: Bearer abcdefghijklmnop123", "soloist --api-key plainvalue"):
            out = redact(text)
            self.assertIn("[hidden]", out, text)
            for secret in (KEY, "abc123", "abcdefgh", "plainvalue"):
                self.assertNotIn(secret, out, text)
        self.assertEqual(redact("task-list max_tokens=5 hasKey=True"), "task-list max_tokens=5 hasKey=True")

    def test_process_command_line(self):
        with mock.patch.object(diagnostics, "_read", return_value=CMD.replace(" ", "\0")):
            self.assertNotIn("spak_", diagnostics._cmd(1))

    def test_diagnostics_already_recorded(self):
        fake = mock.Mock()
        fake.summary.return_value = {"hotspots": [{"busiest": [{"cmd": CMD}]}]}
        fake.recent.return_value = {"samples": [{"cmd": CMD}]}
        with mock.patch.object(claude_api, "_diagnostics", fake):
            self.assertNotIn(KEY, str(claude_api.diagnostics(24, 1)))

    def test_log_written_and_old_lines_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sage.log"
            path.write_text('{"level": "info", "msg": "%s"}\n' % CMD)     # logged before this fix
            with mock.patch.object(logstore, "_LOG_FILE", path), \
                    mock.patch.object(logstore, "_settings", {"enabled": True, "maxBytes": 1 << 20}), \
                    mock.patch("event_registry.simple") as event:
                logstore.info("audio-probe", CMD)
                self.assertNotIn(KEY, path.read_text().splitlines()[-1])
                self.assertNotIn(KEY, str(event.call_args))
                self.assertNotIn(KEY, str(logstore.read()))


if __name__ == "__main__":
    unittest.main()
