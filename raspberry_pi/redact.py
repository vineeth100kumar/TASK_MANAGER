"""Blank out API keys and tokens before text is logged or handed out."""

import re
from typing import Any

_PATTERNS = [re.compile(p, re.I) for p in (
    r"()\b(?:spak|gsk)_[\w-]+",                       # Spotify Soloist and Groq keys
    r"()\bsk-[\w-]{16,}",                             # Anthropic-style keys
    r"(--(?:api-key|token|secret|password)[= ])[^\s\"']+",
    r"((?:api_?key|access_token|refresh_token|client_secret|token|password)=)[^\s&\"']+",
    r"(Bearer )[\w.~+/=-]{16,}",
    r"(/mcp/)[^\s/?#\"']+",                          # the Claude token in the connector address
)]


def redact(value: Any) -> Any:
    """`value` with secrets replaced; walks dicts and lists."""
    if isinstance(value, str):
        for rx in _PATTERNS:
            value = rx.sub(r"\1[hidden]", value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value
