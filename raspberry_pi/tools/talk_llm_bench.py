"""Time Sage Talk's tiny questions on this Pi: cold start, then 20 questions (warm), with tokens/s.

    cd raspberry_pi && SAGE_TALK_LLM=1 venv/bin/python tools/talk_llm_bench.py
    SAGE_TALK_LLM_MODEL=/path/model.gguf venv/bin/python tools/talk_llm_bench.py

Uses the same helper and questions as Talk (llama_helper, talk_gate) and the labelled set in
tests/data/talk_gate_cases.json. "unsure" means the answer's probability was under 0.8.
"""
import json
import os
import sys
import time

os.environ["SAGE_TALK_LLM"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import llama_helper  # noqa: E402
import talk_gate  # noqa: E402

CASES = os.path.join(os.path.dirname(__file__), "..", "tests", "data", "talk_gate_cases.json")
_last = {}
_real_ask = llama_helper.ask


def _spy(body, timeout=None):
    _last["out"] = _real_ask(body, timeout)
    return _last["out"]


llama_helper.ask = _spy


def questions(data, n=20):
    """About n questions, spread over the three types."""
    out = []
    for i in range(n):
        kind = ("confirm_intent", "pick_one", "am_pm")[i % 3]
        out.append((kind, data[kind][(i // 3) * 3 % len(data[kind])]))
    return out


def run(kind, c):
    if kind == "confirm_intent":
        got = talk_gate.confirm_intent(c["text"], c["intent"])
        return {True: "yes", False: "no"}.get(got), c["expect"]
    if kind == "pick_one":
        return talk_gate.pick_one(c["text"], c["options"]), c["expect"]
    return talk_gate.am_pm(c["text"], c["time"]), c["expect"]


def main():
    data = json.load(open(CASES))
    print(f"model {llama_helper.model_path()}; server {llama_helper.server_path()}; free {llama_helper.local_stt.free_mb()} MB")
    t = time.time()
    state = llama_helper.start()
    print(f"cold start: {time.time() - t:.1f}s -> {state}")
    if state != "ready":
        sys.exit("Not ready; run deploy/install_talk.sh --llm, and check free memory.")
    for label in ("cold", "warm"):    # the first pass pays for the prompt cache and the page cache
        right = unsure = 0
        for kind, c in questions(data):
            t = time.time()
            got, want = run(kind, c)
            dt = time.time() - t
            timings = (_last.get("out") or {}).get("timings") or {}
            tps = timings.get("predicted_per_second")
            right += got == want
            unsure += got is None
            print(f"{label:4} {kind:14} {dt:5.2f}s {f'{tps:5.1f} tok/s' if tps else '      -    '} answer={got!r} want={want!r} {c['text'][:40]!r}")
        print(f"{label}: {right}/20 right, {unsure} unsure (unsure becomes a card)")
    llama_helper.stop()


if __name__ == "__main__":
    main()
