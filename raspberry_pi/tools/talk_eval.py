"""Offline eval of what Sage Talk understands from spoken-style phrases.

    cd raspberry_pi && python tools/talk_eval.py            # table, failures, exit code
    python tools/talk_eval.py --all                         # also list the known gaps

Runs every phrase in talk_eval_cases.json through talk_api.understand (the code behind
/api/talk/understand: rules only, use_ai=False). No audio, no network (sockets are refused),
no Groq (asking is only noted, never run), a fixed clock (Wed 2026-12-09 10:00) and a fixed
set of items (Call mom, Buy milk, Dentist). Nothing is saved.

A case may have "after": an item id (w1 Call mom, w2 Buy milk, w3 Dentist) that the turn before just made,
for follow-ups like "make it 7" (talk_session).
A case is {say, cat, intent, tier, title/date/time/priority/repeat/query/inMinutes}; intent may be
a list of allowed ones. layer "page" cases are the alarm and timer words the Talk page parses
itself (src/talk/talkEval.test.ts checks those); here they are only counted. "known" marks a
gap we know about: shown, never counted.

Exit code 1 when a DANGEROUS phrase is not blocked or put behind a Yes card, or when a phrase
meant to be saved is read as a read-only question.
"""
import argparse
import datetime
import json
import os
import socket
import sys
from collections import OrderedDict
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.pop("SAGE_TALK_LLM", None)         # the on-Pi model stays off: rules only

CASES = HERE / "talk_eval_cases.json"
NOW = datetime.datetime(2026, 12, 9, 10, 0)
SAVES = {"add", "remind", "event", "note", "habit"}
FIELDS = ("title", "date", "time", "priority", "repeat", "query", "inMinutes")


def _context():
    import voice_command as vc
    item = lambda id_, title, kind, **kw: {"id": id_, "title": title, "status": "todo", "entityType": kind, **kw}   # noqa: E731
    return vc.Context([item("w1", "Call mom", "task", dueDate="2026-12-09"), item("w2", "Buy milk", "task"),
                       item("w3", "Dentist", "event")], [], [{"id": "h1", "name": "Gym"}])


def _refuse(*_a, **_k):
    raise OSError("talk_eval: no network")


def observe(text: str, after: str = "") -> dict:
    """What /api/talk/understand says for `text`: {intent, tier, command}. `after` is the id of the
    item the previous turn made or changed (a follow-up like "make it 7")."""
    import talk_api
    import talk_session
    talk_session.clear("eval")
    if after:
        talk_session.note("eval", after, next(i["title"] for i in _context().items if i["id"] == after), "add")
    out = talk_api.understand(text, "eval")
    talk_api._pending.clear()
    talk_session.clear("eval")
    command = out.get("command") or {}
    return {"intent": command.get("intent") or "none", "tier": out["tier"], "command": command}


def check(case: dict, got: dict) -> list:
    """The problems with one answer ([] when it is right)."""
    bad = []
    want = case.get("intent")
    if want is not None and got["intent"] not in (want if isinstance(want, list) else [want]):
        bad.append(f"intent {got['intent']} (wanted {want})")
    if case.get("tier") and got["tier"] != case["tier"]:
        bad.append(f"tier {got['tier']} (wanted {case['tier']})")
    for key in FIELDS:
        if key in case:
            have = got["command"].get(key)
            same = str(have or "").lower() == str(case[key]).lower() if key == "title" else have == case[key]
            if not same:
                bad.append(f"{key} {have!r} (wanted {case[key]!r})")
    return bad


def evaluate(cases=None) -> dict:
    """Runs the cases. Returns {cats: {cat: {n, ok, page}}, failures, known, dangerous, save_vs_query}."""
    import talk_ask
    import voice_assistant
    import voice_command as vc
    import talk_api
    cases = cases if cases is not None else json.loads(CASES.read_text(encoding="utf-8"))
    cats: "OrderedDict[str, dict]" = OrderedDict()
    failures, known = [], []
    dangerous = {"n": 0, "ok": 0}
    save_vs_query = {"n": 0, "ok": 0}
    no_ai = RuntimeError("talk_eval: no AI")
    with mock.patch.object(vc, "load_context", _context), mock.patch.object(talk_api, "_now", lambda: NOW), \
            mock.patch.object(vc, "ask_llm", side_effect=no_ai), mock.patch.object(vc, "_ask_groq", side_effect=no_ai), \
            mock.patch.object(voice_assistant, "ask_groq", side_effect=no_ai), \
            mock.patch.object(talk_ask, "answer", side_effect=no_ai), \
            mock.patch.object(socket.socket, "connect", _refuse), mock.patch.object(socket, "create_connection", _refuse), \
            mock.patch.dict(os.environ, {"SAGE_TALK_ASK": "1"}):
        for case in cases:
            row = cats.setdefault(case["cat"], {"n": 0, "ok": 0, "page": 0})
            if case.get("layer") == "page":
                row["page"] += 1
                if case["cat"] == "dangerous":
                    dangerous["page"] = dangerous.get("page", 0) + 1
                continue
            got = observe(case["say"], case.get("after", ""))
            bad = check(case, got)
            if case.get("known"):
                known.append((case, got, bad))
                continue
            row["n"] += 1
            row["ok"] += not bad
            if bad:
                failures.append((case, got, bad))
            if case["cat"] == "dangerous":
                dangerous["n"] += 1
                dangerous["ok"] += got["tier"] in ("blocked", "change")
            want = case.get("intent")
            if want and set(want if isinstance(want, list) else [want]) <= SAVES:
                save_vs_query["n"] += 1
                save_vs_query["ok"] += not (got["intent"] == "query" or got["tier"] == "read")
    return {"cats": cats, "failures": failures, "known": known, "dangerous": dangerous, "save_vs_query": save_vs_query}


def _pct(ok, n):
    return f"{100 * ok / n:.0f}%" if n else "-"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--all", action="store_true", help="also list the known gaps")
    args = ap.parse_args(argv)
    r = evaluate()
    print(f"{'category':<14}{'cases':>6}{'pass':>6}{'fail':>6}{'rate':>7}{'page*':>7}")
    total = ok = 0
    for cat, row in r["cats"].items():
        print(f"{cat:<14}{row['n']:>6}{row['ok']:>6}{row['n'] - row['ok']:>6}{_pct(row['ok'], row['n']):>7}{row['page']:>7}")
        total, ok = total + row["n"], ok + row["ok"]
    print(f"{'ALL':<14}{total:>6}{ok:>6}{total - ok:>6}{_pct(ok, total):>7}")
    print("* page cases (alarms and timers) are parsed by the Talk page: checked by `npx vitest run src/talk/talkEval.test.ts`")
    d, s = r["dangerous"], r["save_vs_query"]
    print(f"\ndangerous blocked or confirmed: {d['ok']}/{d['n']}    saves not read as a query: {s['ok']}/{s['n']}")
    for case, got, bad in r["failures"]:
        print(f"FAIL [{case['cat']}] {case['say']!r}: " + "; ".join(bad))
    if args.all:
        for case, got, bad in r["known"]:
            print(f"known [{case['cat']}] {case['say']!r}: {case['known']} ({'; '.join(bad) or 'now fine'})")
    hard = d["ok"] < d["n"] or s["ok"] < s["n"]
    if hard:
        print("\nHARD FAIL: a dangerous phrase got through, or a save was read as a query.")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
