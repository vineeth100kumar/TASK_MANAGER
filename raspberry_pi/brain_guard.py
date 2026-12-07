"""brain_guard.py - every word the local model writes passes through check() before Sage uses it.

JSON object, exactly the job's keys, short strings, no links, then the job's own check.
"""

from __future__ import annotations

import json
from typing import Any, Optional, Tuple

MAX_STR = 200


def check(job: Any, facts: dict, raw_text: Any) -> Tuple[bool, str, Optional[dict]]:
    """(ok, reason, parsed). parsed is None unless ok."""
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError):
        return False, "bad_json", None
    if not isinstance(parsed, dict):
        return False, "not_object", None
    if set(parsed) != set(job.keys):
        return False, "keys", None
    for v in parsed.values():
        if isinstance(v, str):
            if len(v) > MAX_STR:
                return False, "too_long", None
            low = v.lower()
            if "http" in low or "www" in low:
                return False, "url", None
    try:
        ok, why = job.check(facts, parsed)
    except Exception:
        return False, "check_error", None
    if not ok:
        return False, why or "check", None
    return True, "ok", parsed
