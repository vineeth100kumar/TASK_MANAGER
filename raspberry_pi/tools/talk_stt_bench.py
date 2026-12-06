"""Time local speech to text on this Pi (Phase 0 of Sage Talk): cold, then warm, and peak memory.

    cd raspberry_pi && venv/bin/python tools/talk_stt_bench.py clip5s.wav clip12s.wav
    SAGE_TALK_STT_MODEL=small.en venv/bin/python tools/talk_stt_bench.py clip5s.wav

The first clip includes loading the model (cold). Each clip is then run again (warm).
"""
import os
import resource
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import local_stt  # noqa: E402


def rss_mb(who: int) -> float:
    return resource.getrusage(who).ru_maxrss / 1024  # Linux: kB


def main(paths: list) -> None:
    print(f"model {local_stt.model_name()} in {local_stt.model_dir()}; free {local_stt.free_mb()} MB")
    for label in ("cold", "warm"):
        for path in paths:
            with open(path, "rb") as f:
                wav = f.read()
            t = time.time()
            text = local_stt.transcribe(wav)
            print(f"{label:4} {os.path.basename(path)} {local_stt.clip_seconds(wav):5.1f}s audio -> {time.time() - t:5.2f}s: {text!r}")
            if label == "cold":
                break  # only the first clip is cold; the rest load nothing new
    local_stt.stop_if_idle(float("inf"))  # joined children are what RUSAGE_CHILDREN counts
    # The model lives in the worker, so its peak is the children's; this process only sends bytes.
    print(f"peak RSS: worker {rss_mb(resource.RUSAGE_CHILDREN):.0f} MB, this script {rss_mb(resource.RUSAGE_SELF):.0f} MB")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
