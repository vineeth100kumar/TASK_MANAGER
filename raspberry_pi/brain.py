"""brain.py - background "brain" worker: small local-model jobs, always guarded, never blocking Sage.

OFF unless SAGE_BRAIN is on (then nothing here does anything). A job is a prompt, a grammar, the
exact JSON keys it may answer with, a timeout, a check, an apply and a fallback. The worker asks the
shared llama_helper server, runs brain_guard.check on the answer, then apply() or fallback(); each run
is one row in brain_log (last 500 kept). The AI never deletes, moves dates or changes priority: a job's
apply() decides what it may touch. JOBS holds the jobs (notice: brain_notice.py).
"""

from __future__ import annotations

import os
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

import brain_guard
import llama_helper

KEEP_LOG = 500
QUEUE_MAX = 20

_SCHEMA = "CREATE TABLE IF NOT EXISTS brain_log (ts INTEGER NOT NULL, job TEXT, ms INTEGER, ok INTEGER, reason TEXT)"


@dataclass
class Job:
    prompt: Callable[[dict, str], str]
    grammar: str
    keys: tuple
    n_predict: int
    timeout_s: float
    check: Callable[[dict, dict], tuple]
    apply: Callable[[dict, dict], None]
    fallback: Callable[[dict], None]
    n_probs: int = 0       # >0: ask llama for token probabilities; check() sees them as facts["_probs"]


JOBS: Dict[str, Job] = {}

_q: "queue.Queue" = queue.Queue(maxsize=QUEUE_MAX)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("SAGE_BRAIN", "").strip().lower() in ("1", "true", "yes", "on")


def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def _log(job: str, ms: int, ok: bool, reason: str) -> None:
    try:
        conn = sqlite3.connect(_db())
        try:
            conn.execute(_SCHEMA)
            conn.execute("INSERT INTO brain_log (ts, job, ms, ok, reason) VALUES (?,?,?,?,?)",
                         (int(time.time() * 1000), job, ms, int(ok), reason))
            conn.execute("DELETE FROM brain_log WHERE rowid NOT IN (SELECT rowid FROM brain_log ORDER BY rowid DESC LIMIT ?)",
                         (KEEP_LOG,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"brain: log failed {e}", flush=True)


def _context(facts: dict) -> str:
    """What the local memory knows that fits this job's facts (never the private "_" keys); "" on any trouble."""
    try:
        import memory
        return memory.context(" ".join(str(v) for k, v in facts.items() if not k.startswith("_")))
    except Exception:
        return ""


def _run(job: Job, facts: dict) -> tuple:
    """Ask the model (the HTTP call itself ends at job.timeout_s) and guard the answer: (ok, reason, parsed)."""
    body = {"prompt": job.prompt(facts, _context(facts)), "grammar": job.grammar,
            "n_predict": job.n_predict, "temperature": 0.2}
    if job.n_probs:
        body["n_probs"] = job.n_probs
    try:
        out = llama_helper.ask(body, timeout=job.timeout_s)
    except Exception:
        out = None
    if not isinstance(out, dict):
        return False, "no_answer", None
    if job.n_probs:
        facts = {**facts, "_probs": out.get("completion_probabilities")}
    return brain_guard.check(job, facts, out.get("content"))


def _work(name: str, job: Job, facts: dict) -> None:
    t0 = time.monotonic()
    ok, reason, parsed = _run(job, facts)
    if ok:
        try:
            job.apply(facts, parsed)
        except Exception:
            ok, reason = False, "apply_error"
    if not ok:
        print(f"brain: fallback {name} {reason}", flush=True)
        try:
            job.fallback(facts)
        except Exception as e:
            print(f"brain: fallback failed {name} {e}", flush=True)
    _log(name, int((time.monotonic() - t0) * 1000), ok, reason)


def _loop() -> None:
    while True:
        name, job, facts = _q.get()
        try:
            _work(name, job, facts)
        except Exception as e:
            print(f"brain: worker error {name} {e}", flush=True)


def _name(job: Job) -> str:
    return next((k for k, v in JOBS.items() if v is job), "job")


def submit(job: Job, facts: dict) -> None:
    """Queue a job for the worker. No-op when the brain is off or the job is not in JOBS."""
    global _worker
    if not enabled() or job is None or not any(v is job for v in JOBS.values()):
        return
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_loop, daemon=True, name="brain-worker")
            _worker.start()
    try:
        _q.put_nowait((_name(job), job, facts))
    except queue.Full:
        print(f"brain: dropped {_name(job)} queue full", flush=True)


def run_now(job: Job, facts: dict) -> Optional[dict]:
    """Synchronous, bounded by job.timeout_s: the checked output, or None. No apply, no fallback."""
    if not enabled() or job is None:
        return None
    t0 = time.monotonic()
    ok, reason, parsed = _run(job, facts)
    name = _name(job)
    if not ok:
        print(f"brain: fallback {name} {reason}", flush=True)
    _log(name, int((time.monotonic() - t0) * 1000), ok, reason)
    return parsed if ok else None
