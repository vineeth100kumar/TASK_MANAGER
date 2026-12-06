"""Tests for local speech to text (local_stt.py) and the engine switch in voice_stt.transcribe.
No faster-whisper needed: the worker process is replaced by a fake.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import io
import os
import sys
import unittest
import wave
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import local_stt  # noqa: E402
import voice_stt  # noqa: E402


def wav(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return buf.getvalue()


class FakeConn:
    def __init__(self, answer=("ok", "set a timer for five minutes")):
        self.answer, self.sent, self.closed = answer, [], False

    def send_bytes(self, b):
        self.sent.append(b)

    def poll(self, timeout):
        return True

    def recv(self):
        return self.answer

    def close(self):
        self.closed = True


class FakeProc:
    def __init__(self):
        self.stopped = False

    def is_alive(self):
        return not self.stopped

    def terminate(self):
        self.stopped = True

    def join(self, t=None):
        pass


class LocalSTTTests(unittest.TestCase):
    def setUp(self):
        local_stt._stop()
        self.conn = FakeConn()
        self.starts = 0

        def fake_start():
            self.starts += 1
            local_stt._proc, local_stt._conn = FakeProc(), self.conn

        p = mock.patch.object(local_stt, "_start", fake_start)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(local_stt._stop)

    def test_one_worker_serves_every_clip(self):
        self.assertEqual(local_stt.transcribe(wav(2)), "set a timer for five minutes")
        local_stt.transcribe(wav(2))
        self.assertEqual(self.starts, 1)
        self.assertEqual(len(self.conn.sent), 2)

    def test_over_twenty_seconds_is_refused_before_any_work(self):
        with self.assertRaises(local_stt.LocalSTTError) as cm:
            local_stt.transcribe(wav(21))
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(self.starts, 0)

    def test_not_a_wav_is_refused(self):
        with self.assertRaises(local_stt.LocalSTTError):
            local_stt.transcribe(b"x" * 2000)

    def test_idle_worker_is_stopped_busy_one_is_not(self):
        local_stt.transcribe(wav(1))
        proc = local_stt._proc
        self.assertFalse(local_stt.stop_if_idle(local_stt._last + 10))
        self.assertTrue(local_stt.stop_if_idle(local_stt._last + 301))
        self.assertTrue(proc.stopped)
        self.assertTrue(self.conn.closed)
        self.assertIsNone(local_stt._proc)
        local_stt.transcribe(wav(1))          # the next clip starts a new one
        self.assertEqual(self.starts, 2)

    def test_truncated_header_is_415(self):
        with self.assertRaises(local_stt.LocalSTTError) as cm:
            local_stt.clip_seconds(wav(1)[:30] + b"\0" * 4)
        self.assertEqual(cm.exception.status, 415)

    def test_timeout_kills_worker_and_next_clip_starts_fresh(self):
        killed = []
        stuck = {"on": True}
        self.conn.poll = lambda t: (killed.append(("poll", t)), not stuck["on"])[1]
        with self.assertRaises(local_stt.LocalSTTError):
            local_stt.transcribe(wav(1))
        self.assertEqual(killed[0], ("poll", local_stt.CALL_TIMEOUT_S))    # cold
        self.assertIsNone(local_stt._proc)
        stuck["on"] = False
        local_stt.transcribe(wav(1))
        self.assertEqual(self.starts, 2)
        stuck["on"] = True
        with self.assertRaises(local_stt.LocalSTTError):
            local_stt.transcribe(wav(1))
        self.assertEqual(killed[-1], ("poll", local_stt.WARM_TIMEOUT_S))   # warm

    def test_stop_kills_a_worker_that_ignores_terminate(self):
        class Stubborn(FakeProc):
            killed = False

            def terminate(self):
                pass

            def kill(self):
                self.killed, self.stopped = True, True

        proc = Stubborn()
        local_stt._proc, local_stt._conn = proc, self.conn
        local_stt._stop()
        self.assertTrue(proc.killed)

    def test_crashed_worker_restarts(self):
        local_stt.transcribe(wav(1))
        local_stt._proc.stopped = True        # is_alive() now False
        local_stt.transcribe(wav(1))
        self.assertEqual(self.starts, 2)

    def test_worker_error_is_reported(self):
        self.conn.answer = ("err", "RuntimeError")
        with self.assertRaises(local_stt.LocalSTTError):
            local_stt.transcribe(wav(1))


class MemoryTests(unittest.TestCase):
    def test_low_memory_refuses_to_start_the_worker(self):
        local_stt._stop()
        with mock.patch.object(local_stt, "free_mb", return_value=100), \
                mock.patch("multiprocessing.get_context") as ctx:
            with self.assertRaises(local_stt.LocalSTTError) as cm:
                local_stt.transcribe(wav(1))
        self.assertEqual(cm.exception.status, 503)
        ctx.assert_not_called()

    def test_free_mb_reads_memavailable(self):
        with mock.patch("builtins.open", mock.mock_open(read_data="MemTotal: 4000000 kB\nMemAvailable: 2048000 kB\n")):
            self.assertEqual(local_stt.free_mb(), 2000)


class EngineSwitchTests(unittest.TestCase):
    AUDIO = b"x" * 2000

    def run_stt(self, **env):
        with mock.patch.dict(os.environ, env, clear=False):
            return asyncio.run(voice_stt.transcribe(self.AUDIO, "audio/wav", 2.0, False))

    def test_local_when_on_and_groq_never_touched(self):
        with mock.patch.object(local_stt, "transcribe", return_value="alarm at five thirty") as t, \
                mock.patch("httpx.AsyncClient") as http, \
                mock.patch("canvas_thinker.groq_key") as key, \
                mock.patch.object(voice_stt.budget, "spend") as spend:
            self.assertEqual(self.run_stt(SAGE_TALK_LOCAL_ONLY="1"), "alarm at five thirty")
        t.assert_called_once_with(self.AUDIO)
        http.assert_not_called()
        key.assert_not_called()
        spend.assert_not_called()

    def test_noise_from_local_is_dropped(self):
        with mock.patch.object(local_stt, "transcribe", return_value="Thank you."):
            self.assertEqual(self.run_stt(SAGE_TALK_LOCAL_ONLY="1"), "")

    def test_local_errors_become_voice_errors(self):
        with mock.patch.object(local_stt, "transcribe", side_effect=local_stt.LocalSTTError("too long", 413)):
            with self.assertRaises(voice_stt.VoiceError) as cm:
                self.run_stt(SAGE_TALK_LOCAL_ONLY="1")
        self.assertEqual(cm.exception.status, 413)

    def test_off_by_default_keeps_groq(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("SAGE_TALK_LOCAL_ONLY", None)
            self.assertFalse(voice_stt.local_only())
            with mock.patch.object(local_stt, "transcribe") as t, mock.patch("canvas_thinker.groq_key", return_value=""):
                with self.assertRaises(voice_stt.VoiceError) as cm:
                    asyncio.run(voice_stt.transcribe(self.AUDIO, "audio/wav", 2.0, False))
        self.assertIn("Groq key", str(cm.exception))
        t.assert_not_called()


class WavSamplesTests(unittest.TestCase):
    """faster-whisper must get samples, not a file object: it decodes files with PyAV, which is too old on some Pis."""

    def test_converts_16k_mono_wav(self):
        import numpy as np
        out = local_stt.wav_samples(wav(0.5))
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 8000)

    def test_rejects_other_formats(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(b"\0" * 400)
        with self.assertRaises(ValueError):
            local_stt.wav_samples(buf.getvalue())

    def test_worker_passes_samples_to_the_model(self):
        import numpy as np
        seen = []

        class Seg:
            text = " hello "

        class FakeModel:
            def __init__(self, *a, **k):
                pass

            def transcribe(self, audio, **k):
                seen.append(audio)
                return [Seg()], None

        class Conn:
            def __init__(self):
                self.left, self.out = [wav(0.2)], []

            def recv_bytes(self):
                if self.left:
                    return self.left.pop()
                raise EOFError

            def send(self, m):
                self.out.append(m)

        fake_fw = mock.MagicMock(WhisperModel=FakeModel)
        conn = Conn()
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_fw, "lowprio": mock.MagicMock()}):
            local_stt._worker(conn, "base.en", "/nowhere")
        self.assertEqual(conn.out, [("ok", "hello")])
        self.assertIsInstance(seen[0], np.ndarray)

if __name__ == "__main__":
    unittest.main()
