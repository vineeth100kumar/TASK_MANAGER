"""local_stt.py - speech to text on the Pi itself (faster-whisper), so a clip never leaves it.

voice_stt.transcribe always uses this (speech never goes to a cloud service). One
low-priority worker process holds the model and is reused for every clip (loading it from
the SD card takes seconds), then is stopped after SAGE_TALK_IDLE_S seconds without a clip.
The model is fetched ahead by deploy/install_talk.sh; it is never downloaded here.
"""

from __future__ import annotations

import io
import multiprocessing
import os
import struct
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

MAX_SECONDS = 20.0
CALL_TIMEOUT_S = 120.0       # the first clip: a cold model load plus the clip
WARM_TIMEOUT_S = 20.0        # once a clip has succeeded the model is loaded
PROMPT = "Sage."             # a one-word hint so "Sage" is spelled right; never put example commands here (Whisper repeats its hint on noise)


class LocalSTTError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def model_name() -> str:
    return os.environ.get("SAGE_TALK_STT_MODEL", "").strip() or "base.en"


def model_dir() -> Path:
    """On the SD card when it is there (the boot drive is far too slow), else next to the data."""
    card = Path("/mnt/sagedata")
    base = card if card.is_dir() else Path(os.environ.get("SAGE_DB_PATH", "sage_sync.db")).resolve().parent
    return base / "sage_talk_models"


def free_mb() -> Optional[int]:
    """MemAvailable in MB, None where /proc/meminfo isn't there."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def clip_seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav)) as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (wave.Error, EOFError, struct.error):
        raise LocalSTTError("Local voice needs a WAV clip.", 415)


def wav_samples(wav: bytes) -> Any:
    """A 16 kHz mono 16-bit WAV as float32 samples, so faster-whisper never needs PyAV to decode it
    (the PyAV on some Pis is too old: "open() got an unexpected keyword argument 'metadata_errors'")."""
    import numpy as np
    with wave.open(io.BytesIO(wav)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise ValueError("clip must be 16 kHz mono 16-bit WAV")
        pcm = w.readframes(w.getnframes())
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def _worker(conn: Any, name: str, path: str) -> None:
    """The worker process: load the model once, then answer clips until the pipe closes."""
    import lowprio
    lowprio.lower(10)
    from faster_whisper import WhisperModel
    model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=3,
                         download_root=path, local_files_only=True)
    while True:
        try:
            wav = conn.recv_bytes()
        except (EOFError, OSError):
            return
        try:
            segments, _ = model.transcribe(wav_samples(wav), language="en", initial_prompt=PROMPT,
                                           vad_filter=True, condition_on_previous_text=False)
            conn.send(("ok", " ".join(s.text.strip() for s in segments).strip()))
        except Exception as e:  # keep the model loaded for the next clip
            import traceback
            traceback.print_exc()   # full trace goes to the service log
            last = traceback.extract_tb(e.__traceback__)[-1]
            conn.send(("err", f"{e.__class__.__name__}: {e} ({os.path.basename(last.filename)}:{last.lineno})"))


_lock = threading.Lock()
_proc: Any = None
_conn: Any = None
_last = 0.0
_timer: Optional[threading.Timer] = None
_warm = False   # a clip has succeeded on the current worker


def _start() -> None:
    global _proc, _conn
    left, need = free_mb(), _env_int("SAGE_TALK_MIN_FREE_MB", 300)
    if left is not None and left < need:
        raise LocalSTTError("The Pi is low on memory right now. Try again in a moment.", 503)
    ctx = multiprocessing.get_context("spawn")
    _conn, child = ctx.Pipe()
    _proc = ctx.Process(target=_worker, args=(child, model_name(), str(model_dir())), daemon=True)
    _proc.start()
    child.close()


def _stop() -> None:
    global _proc, _conn, _warm
    _warm = False
    if _proc is not None:
        _proc.terminate()
        _proc.join(5)
        if _proc.is_alive():
            _proc.kill()
            _proc.join()
    if _conn is not None:
        _conn.close()
    _proc = _conn = None


def stop_if_idle(now: Optional[float] = None) -> bool:
    """Stop the worker when no clip came for SAGE_TALK_IDLE_S seconds. True if it stopped."""
    with _lock:
        if _proc is None or (time.monotonic() if now is None else now) - _last < _env_int("SAGE_TALK_IDLE_S", 300):
            return False
        _stop()
        return True


def _arm_idle_timer() -> None:
    global _timer
    if _timer is not None:
        _timer.cancel()
    _timer = threading.Timer(_env_int("SAGE_TALK_IDLE_S", 300) + 1, stop_if_idle)
    _timer.daemon = True
    _timer.start()


def transcribe(wav_bytes: bytes) -> str:
    """The words in one WAV clip, "" for none. Blocks; call it from a thread."""
    global _last, _warm
    if clip_seconds(wav_bytes) > MAX_SECONDS:
        raise LocalSTTError("That clip is too long.", 413)
    with _lock:
        if _proc is None or not _proc.is_alive():
            _stop()
            _start()
        _last = time.monotonic()
        try:
            _conn.send_bytes(wav_bytes)
            if not _conn.poll(WARM_TIMEOUT_S if _warm else CALL_TIMEOUT_S):
                raise TimeoutError
            kind, value = _conn.recv()
        except (TimeoutError, EOFError, OSError):
            _stop()
            raise LocalSTTError("Local voice didn't answer. Is faster-whisper installed? Run: sudo deploy/install_pi.sh --only talk", 502)
        _last = time.monotonic()
        _warm = kind == "ok"
        _arm_idle_timer()
    if kind != "ok":
        raise LocalSTTError(f"Local voice failed: {value}", 502)
    return value


def warm() -> None:
    """Start the worker in the background so the model loads before the first clip. Never raises."""
    def go() -> None:
        global _last
        with _lock:
            try:
                if _proc is None or not _proc.is_alive():
                    _stop()
                    _start()
                _last = time.monotonic()
                _arm_idle_timer()
            except LocalSTTError:
                pass
    threading.Thread(target=go, daemon=True, name="stt-warm").start()
