"""llama_helper.py - a small llama.cpp `llama-server` on this Pi, for Sage Talk's tiny questions.

OFF unless SAGE_TALK_LLM is on. The server listens on 127.0.0.1 only, on a random free port,
behind a random token made fresh at each start (passed in the LLAMA_API_KEY environment variable, not on argv, so ps can't show it). It starts lazily (warm() or the first
question), runs at low priority, and is stopped after SAGE_TALK_IDLE_S seconds (default 30 min) without a question.
It refuses to start when MemAvailable is under SAGE_TALK_MIN_FREE_MB_LLM (1200) or a post or reel is
being drawn (reels.py and posts.py share posts._lock). Two failures in a row mean "skip for 60 s".

Questions go one at a time through ask(); it never waits for a cold start: when the server is not
ready it starts it in the background and answers None, and Talk shows its normal card.
The binary and the GGUF are put in place ahead by deploy/install_talk.sh --llm, never fetched here.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

import local_stt

MODEL_FILE = "Llama-3.2-1B-Instruct-Q4_K_M.gguf"
LOAD_TIMEOUT_S = 90.0        # a cold model load from the SD card
FAILURES_TO_SKIP = 2
SKIP_S = 60.0

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 127.0.0.1 never goes through a proxy

_lock = threading.RLock()        # guards the state below; never held while waiting on the network
_ask_lock = threading.Lock()     # one question at a time
_proc: Optional[subprocess.Popen] = None
_port = 0
_token = ""
_starting = False
_ready = False
_last = 0.0                      # time.monotonic() of the last question
_failures = 0
_skip_until = 0.0
_why = ""                        # "memory" or "render" when the last start was refused for it
_timer: Optional[threading.Timer] = None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _now() -> float:
    return time.monotonic()


def talk_enabled() -> bool:
    """Talk's own switch: SAGE_BRAIN alone runs the server for the brain but leaves Talk's gate off."""
    return os.environ.get("SAGE_TALK_LLM", "").strip().lower() in ("1", "true", "yes", "on")


def enabled() -> bool:
    return any(os.environ.get(k, "").strip().lower() in ("1", "true", "yes", "on") for k in ("SAGE_TALK_LLM", "SAGE_BRAIN"))


def model_path() -> Path:
    given = os.environ.get("SAGE_TALK_LLM_MODEL", "").strip()
    return Path(given) if given else local_stt.model_dir() / MODEL_FILE


def server_path() -> Optional[str]:
    given = os.environ.get("SAGE_TALK_LLAMA_SERVER", "").strip()
    if given:
        return given if os.access(given, os.X_OK) else None
    built = local_stt.model_dir().parent / "llama.cpp" / "build" / "bin" / "llama-server"
    return str(built) if built.is_file() else shutil.which("llama-server")


def timeout_s() -> float:
    return _env_float("SAGE_TALK_LLM_TIMEOUT_S", 6.0)


def _min_free_mb() -> int:
    return int(_env_float("SAGE_TALK_MIN_FREE_MB_LLM", 1200))


def _idle_s() -> float:
    return _env_float("SAGE_TALK_IDLE_S", 1800.0)


def render_busy() -> bool:
    """A post or reel is being drawn. reels.py and posts.py both hold posts._lock (an asyncio
    lock) for the whole render, so its locked() flag is the clean signal. Not imported here:
    if posts was never loaded, nothing can be rendering."""
    posts = sys.modules.get("posts")
    lock = getattr(posts, "_lock", None)
    try:
        return bool(lock is not None and lock.locked())
    except Exception:
        return False


def _alive() -> bool:
    return _proc is not None and _proc.poll() is None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _take_locked() -> Optional[subprocess.Popen]:
    """Forget the server (state only, instant; call with _lock held) and hand back its process."""
    global _proc, _ready, _starting
    _ready = _starting = False
    proc, _proc = _proc, None
    return proc


def _reap(proc: Optional[subprocess.Popen]) -> None:
    """Terminate and wait for a process taken by _take_locked. Call WITHOUT _lock: the wait can take 5 s."""
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _forget_dead_locked() -> None:
    """A server that died on its own: poll() reaps it, then the state stops saying ready."""
    global _proc, _ready
    if _proc is not None and not _starting and _proc.poll() is not None:
        _proc, _ready = None, False


def stop() -> None:
    with _lock:
        proc = _take_locked()
    _reap(proc)


def _fail() -> None:
    """Count a failure; the second in a row stops the server and skips it for a minute."""
    global _failures, _skip_until
    proc = None
    with _lock:
        _failures += 1
        if _failures >= FAILURES_TO_SKIP:
            _failures = 0
            _skip_until = _now() + SKIP_S
            proc = _take_locked()
    _reap(proc)


def _breaker_open() -> bool:
    return _now() < _skip_until


def status() -> str:
    """off | loading | ready | low_memory | busy (a render) | missing | failed (off also means idle-stopped: it starts when asked)."""
    with _lock:
        _forget_dead_locked()
        if not enabled():
            return "off"
        if _ready and _alive():
            return "ready"
        if _starting:
            return "loading"
        if not model_path().is_file() or not server_path():
            return "missing"
        if _breaker_open():
            return "failed"
        if _why:
            return "busy" if _why == "render" else "low_memory"
        return "off"


def _http(path: str, body: Optional[dict], timeout: float, token: str, port: int) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if body is not None else "GET",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def start() -> str:
    """Bring the server up and wait for it. Returns status(). Never raises."""
    global _proc, _port, _token, _starting, _ready, _why, _last
    with _lock:
        if not enabled() or _starting or (_ready and _alive()):
            return status()
        if not model_path().is_file() or not (binary := server_path()):
            return status()
        if _breaker_open():
            return status()
        left = local_stt.free_mb()
        if render_busy():
            _why = "render"
            return status()
        if left is not None and left < _min_free_mb():
            _why = "memory"
            return status()
        _why = ""
        _reap(_take_locked())               # a dead one or none (an alive one returned above), so instant
        _port, _token = _free_port(), secrets.token_urlsafe(24)
        try:
            import lowprio
            _proc = subprocess.Popen(
                [binary, "-m", str(model_path()), "--host", "127.0.0.1", "--port", str(_port),
                 "-c", os.environ.get("SAGE_LLM_CTX", "2048").strip() or "2048", "-t", "3", "-np", "1"],
                env={**os.environ, "LLAMA_API_KEY": _token},       # llama-server reads its key from here
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                preexec_fn=lambda: lowprio.lower(10))
        except OSError:
            _proc = None
            _fail()
            return status()
        _starting, _last = True, _now()
        proc, port, token = _proc, _port, _token
    up = False
    deadline = _now() + _env_float("SAGE_TALK_LLM_LOAD_S", LOAD_TIMEOUT_S)
    while _now() < deadline and proc.poll() is None:
        try:
            if _http("/health", None, 2.0, token, port).get("status", "ok") == "ok":
                up = True
                break
        except (OSError, ValueError):       # not listening yet, or still loading (503)
            pass
        time.sleep(0.2)
    with _lock:
        if _proc is not proc:               # stopped meanwhile
            return status()
        _starting = False
        if up:
            _ready, _last = True, _now()
    if up:
        _arm_idle_timer()
        for hook in list(on_ready):          # e.g. Talk reads its long fixed prompt once so later turns reuse it
            threading.Thread(target=hook, daemon=True, name="llama-prime").start()
    else:
        _fail()
        with _lock:
            gone = _take_locked() if _proc is proc else None
        _reap(gone)
    return status()


on_ready: list = []     # callables run (each in its own thread) each time the server comes up


def warm() -> None:
    """Start the server in the background (a no-op when off, loading or ready)."""
    if enabled() and status() in ("off", "low_memory", "busy"):
        threading.Thread(target=start, daemon=True, name="llama-warm").start()


def ask(body: dict, timeout: Optional[float] = None) -> Optional[dict]:
    """POST one /completion request. None when the server isn't ready (it is started for next time),
    or the request failed or timed out (counted for the breaker). `timeout` (seconds, default
    timeout_s()) bounds both the wait for the ask lock and the HTTP call, so a short caller never
    holds the lock longer than it asked for."""
    global _last, _failures
    if not enabled():
        return None
    limit = timeout_s() if timeout is None else timeout
    t0 = time.monotonic()
    if not _ask_lock.acquire(timeout=-1 if timeout is None else limit):
        return None
    if timeout is not None:                 # one budget for lock wait + HTTP, not one each
        limit = max(0.05, limit - (time.monotonic() - t0))
    try:
        with _lock:
            _forget_dead_locked()
            ok = _ready and _alive()
            port, token = _port, _token
            if ok:
                _last = _now()              # same locked section as the check: the idle stop can't slip in between
        if not ok:
            warm()
            return None
        try:
            out = _http("/completion", body, limit, token, port)
        except (OSError, ValueError):       # includes timeouts and a dead server
            _fail()
            return None
        with _lock:
            _failures, _last = 0, _now()
        _arm_idle_timer()
        return out
    finally:
        _ask_lock.release()


def stop_if_idle(now: Optional[float] = None) -> bool:
    """Stop the server when no question came for SAGE_TALK_IDLE_S seconds. True if it stopped."""
    with _lock:
        _forget_dead_locked()
        if not _alive() or _starting or (_now() if now is None else now) - _last < _idle_s():
            return False
        proc = _take_locked()
    _reap(proc)
    return True


def _arm_idle_timer() -> None:
    global _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(_idle_s() + 1, stop_if_idle)
        _timer.daemon = True
        _timer.start()


def reset() -> None:
    """Forget failures and stop the server (tests)."""
    global _failures, _skip_until, _why
    with _lock:
        proc = _take_locked()
        _failures, _skip_until, _why = 0, 0.0, ""
        if _timer is not None:
            _timer.cancel()
    _reap(proc)
