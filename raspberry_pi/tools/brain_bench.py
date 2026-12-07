"""Pi benchmark for small local "brain" models (PR 1 of Sage local AI + Hermes). Changes no Sage behaviour.

For each GGUF, start llama-server, run 30 fixed prompts under GBNF grammars (10 notification lines,
10 rushed task-name tidies, 10 yes/no decisions; temperature 0.2, n_predict 64) and print model x job ->
median ms, p90 ms, JSON-valid %, peak RSS MB of the server process.

    cd raspberry_pi && venv/bin/python tools/brain_bench.py --model PATH.gguf [--model PATH2.gguf ...]
    venv/bin/python tools/brain_bench.py --hermes --hermes-venv ~/hermes-venv     # import check + idle RSS

--server PATH picks llama-server (default: the one install_talk.sh --llm builds, else PATH).
--hermes only checks that Hermes Agent imports; it never installs anything.
"""
import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.request

N_PREDICT = 64
TEMPERATURE = 0.2
JOBS = ("notify", "tidy", "decide")

GRAMMARS = {
    "notify": r'''root ::= "{\"line\": \"" [^"\\\n]{1,200} "\"}"''',
    "tidy": r'''root ::= "{\"title\": \"" [^"\\\n]{1,120} "\"}"''',
    "decide": r'''root ::= "{\"say\": \"" ("yes" | "no") "\"}"''',
}
KEYS = {"notify": "line", "tidy": "title", "decide": "say"}

_NOTIFY = [("message", "Priya", "Priya"), ("call", "Dr Rao", "the doctor"), ("email", "Amazon", "Amazon"),
           ("message", "Mum", "Mum"), ("missed call", "Arun", "Arun"), ("reminder", "Sage", "you"),
           ("message", "Landlord", "the landlord"), ("email", "Bank", "the bank"),
           ("call", "Neha", "Neha"), ("message", "Ravi", "Ravi")]
_TIDY = ["buy milk n eggs tmrw", "call plumber abt leak!!", "email rahul re invoice", "pay elec bill fri",
         "book dentist nxt wk", "fix wifi router", "renew passport sometime", "send slides 2 priya",
         "pick up dry cleaning", "reply to landlord abt rent"]
_DECIDE = ["Did they say to mark it done?", "Is 'tomorrow' a request to move the task to the next day?",
           "Does 'add milk' mean create a new task?", "Is 'cancel the alarm' asking to delete a task?",
           "Does 'what is on today' ask a question about the day?", "Is 'snooze it' a request to postpone?",
           "Does 'hello' ask for any action?", "Is 'remind me at 5' a request to set a reminder?",
           "Does 'play some music' create a task?", "Is 'mark gym done' a request to finish a task?"]


def prompts():
    """The 30 fixed (job, prompt) pairs."""
    out = [("notify", f'Write one short spoken line (under 15 words) announcing a {k} from {n}. '
                      f'Address the listener as "{c}". Reply as JSON {{"line": string}}.') for k, n, c in _NOTIFY]
    out += [("tidy", f'Tidy this rushed task name into a clear title, same meaning: "{t}". '
                     f'Reply as JSON {{"title": string}}.') for t in _TIDY]
    out += [("decide", f'{q} Answer yes or no as JSON {{"say": "yes" | "no"}}.') for q in _DECIDE]
    return out


def percentile(values, pct):
    """Nearest-rank percentile (pct 0-100). None for no values."""
    if not values:
        return None
    s = sorted(values)
    k = max(1, -(-len(s) * pct // 100))     # ceil(len * pct / 100), at least rank 1
    return s[int(k) - 1]


def json_valid(text, job):
    """True when text is one JSON object with only the job's key, a non-empty string (yes/no for decide)."""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return False
    key = KEYS.get(job)
    if not isinstance(obj, dict) or list(obj) != [key]:
        return False
    v = obj[key]
    if job == "decide":
        return v in ("yes", "no")
    return isinstance(v, str) and bool(v.strip())


def summarize(rows):
    """rows: [(ms, valid)] -> {median_ms, p90_ms, valid_pct}."""
    if not rows:
        return {"median_ms": None, "p90_ms": None, "valid_pct": None}
    ms = [r[0] for r in rows]
    return {"median_ms": statistics.median(ms), "p90_ms": percentile(ms, 90),
            "valid_pct": 100.0 * sum(1 for r in rows if r[1]) / len(rows)}


def peak_rss_mb(pid):
    """Peak resident set (VmHWM) of a process in MB, or None where /proc is missing."""
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    return None


def format_table(results):
    """results: [(model, job, summary, rss_mb)] -> table text."""
    head = f"{'model':32} {'job':7} {'median ms':>10} {'p90 ms':>9} {'valid %':>8} {'peak RSS MB':>12}"
    lines = [head, "-" * len(head)]
    for model, job, s, rss in results:
        f = lambda v, p: "-" if v is None else format(v, p)
        lines.append(f"{model[:32]:32} {job:7} {f(s['median_ms'], '.0f'):>10} {f(s['p90_ms'], '.0f'):>9} "
                     f"{f(s['valid_pct'], '.0f'):>8} {f(rss, '.0f'):>12}")
    return "\n".join(lines)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post(port, path, body, timeout):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    # no proxies: this is localhost
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def find_server(given):
    if given:
        return given
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        import llama_helper
        return llama_helper.server_path()
    except Exception:
        return shutil.which("llama-server")


def bench_model(binary, model, load_s=180, timeout=120):
    """Start llama-server on model, run the 30 prompts. Returns [(job, summary)], peak_rss_mb."""
    port = _free_port()
    proc = subprocess.Popen([binary, "-m", model, "--host", "127.0.0.1", "--port", str(port),
                             "-c", "512", "-t", "3", "-np", "1"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + load_s
        while True:
            if proc.poll() is not None:
                raise RuntimeError("llama-server exited while loading")
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                        f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    if json.loads(r.read().decode() or "{}").get("status", "ok") == "ok":
                        break
            except (OSError, ValueError):
                pass
            if time.time() > deadline:
                raise RuntimeError("llama-server did not become ready")
            time.sleep(0.3)
        rows = {j: [] for j in JOBS}
        for job, text in prompts():
            t = time.time()
            try:
                out = _post(port, "/completion", {"prompt": text, "grammar": GRAMMARS[job], "n_predict": N_PREDICT,
                                                  "temperature": TEMPERATURE, "cache_prompt": False}, timeout)
                ok = json_valid(out.get("content", ""), job)
            except (OSError, ValueError):
                ok = False
            rows[job].append(((time.time() - t) * 1000, ok))
        return [(j, summarize(rows[j])) for j in JOBS], peak_rss_mb(proc.pid)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


# Hermes Agent (Nous Research): PyPI "hermes-agent"; its docs ("Using Hermes as a Python Library") import
# `from run_agent import AIAgent`. Names taken from those docs and PyPI; not run on a Pi yet.
HERMES_PIP = "hermes-agent"
HERMES_MODULE = "run_agent"
_HERMES_PROBE = (
    "import importlib,sys\n"
    f"importlib.import_module({HERMES_MODULE!r})\n"
    "rss=0\n"
    "for l in open('/proc/self/status'):\n"
    "    if l.startswith('VmRSS:'): rss=int(l.split()[1])/1024\n"
    "print(rss)\n")


def hermes_check(venv):
    """Import Hermes in the venv's python. Returns (ok, idle_rss_mb, detail). Never installs."""
    py = os.path.join(os.path.expanduser(venv), "bin", "python")
    if not os.path.exists(py):
        return False, None, f"no python at {py}"
    try:
        r = subprocess.run([py, "-I", "-c", _HERMES_PROBE], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, None, str(e)
    if r.returncode != 0:
        return False, None, (r.stderr.strip().splitlines() or ["import failed"])[-1]
    try:
        return True, float(r.stdout.strip().splitlines()[-1]), ""
    except (ValueError, IndexError):
        return True, None, "imported, RSS unreadable"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", action="append", default=[], metavar="PATH", help="GGUF to test (repeatable)")
    ap.add_argument("--server", help="llama-server binary")
    ap.add_argument("--hermes", action="store_true", help="check Hermes Agent imports")
    ap.add_argument("--hermes-venv", metavar="PATH", help="venv that should hold Hermes Agent")
    a = ap.parse_args(argv)
    if not a.model and not a.hermes:
        ap.error("give --model PATH and/or --hermes --hermes-venv PATH")
    if a.model:
        binary = find_server(a.server)
        if not binary:
            sys.exit("No llama-server found: run deploy/install_talk.sh --llm, or pass --server PATH.")
        results = []
        for m in a.model:
            if not os.path.isfile(m):
                print(f"skip {m}: not a file")
                continue
            try:
                per_job, rss = bench_model(binary, m)
            except RuntimeError as e:
                print(f"skip {m}: {e}")
                continue
            results += [(os.path.basename(m), j, s, rss) for j, s in per_job]
        print(format_table(results))
    if a.hermes:
        if not a.hermes_venv:
            ap.error("--hermes needs --hermes-venv PATH")
        ok, rss, detail = hermes_check(a.hermes_venv)
        print(f"hermes import ok: {'yes' if ok else 'no'}; idle RSS MB: {'-' if rss is None else f'{rss:.0f}'}"
              + (f" ({detail})" if detail else ""))
        if not ok:
            v = a.hermes_venv
            print(f"Not installed here. To try it (this script never installs):\n"
                  f"  python3 -m venv {v} && {v}/bin/pip install {HERMES_PIP}")


if __name__ == "__main__":
    main()
