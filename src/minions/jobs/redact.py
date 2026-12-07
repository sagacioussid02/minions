"""Mask credentials in job errors before they are stored (amendment A9).

Job errors are exception strings from GitHub, the LLM API and the database,
and tenants read them in HQ. Redaction happens at write time, so no reader
has to remember to do it.
"""

from __future__ import annotations

import re

MAX_ERROR_CHARS = 2000
_TRUNCATED = " … [truncated]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # GitHub tokens: classic/OAuth/user/server/refresh, then fine-grained PATs.
    (re.compile(r"\b(gh[pousr]_)[A-Za-z0-9]{10,}"), r"\1***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"), "github_pat_***"),
    # Anthropic API keys.
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{6,}"), "sk-ant-***"),
    # Authorization headers.
    (re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 ***"),
    # Credentials in any URL: postgresql://user:pass@host, https://x-access-token:tok@github.com
    (re.compile(r"(://)[^\s:/@]+:[^\s@/]+@"), r"\1***:***@"),
)


def redact(text: str) -> str:
    """Return ``text`` with known credential shapes masked, ≤ 2000 chars."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    if len(text) > MAX_ERROR_CHARS:
        text = text[: MAX_ERROR_CHARS - len(_TRUNCATED)] + _TRUNCATED
    return text
