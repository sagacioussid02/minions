"""Redaction for anything an incident writes outside the database.

The product repo is public (openspec self-healing-ops D2, D4, D5). An issue,
comment or PR built from a job error must carry no tenant id, project or repo
name, site URL, email, or raw error text. This module is that gate.

Two layers:

1. **Known identifiers.** The sweep knows which tenants an incident affects,
   so it passes their identifiers (project slug and name, repo, site URL,
   owner email). Each is replaced wherever it appears, quoted or not. This
   is what catches an unquoted project name in prose.
2. **Shapes.** URLs, emails, UUIDs, commit SHAs, timestamps, quoted strings,
   host names, ``owner/repo`` pairs and numbers are replaced by placeholders.

``redact_or_none`` is the gate for public text: after both layers it looks
for anything still shaped like an identifier it couldn't classify (a stray
``@``, a slash pair that isn't a code path, a long token) and returns None.
The caller then posts only "details in incident <id>". Never weaken this
check without an operator-approved PR: it is on the never-auto-approve list.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# Order matters: URLs before hosts and slash pairs, emails before hosts,
# timestamps before numbers, UUIDs before SHAs.
_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Trailing punctuation ("…/pull/3: manifest") belongs to the sentence.
    (re.compile(r"https?://[^\s'\"<>)\]]*[^\s'\"<>)\]:.,;!?]", re.I), "<url>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "<email>"),
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
        "<uuid>",
    ),
    (
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?"
            r"(?:Z|[+-]\d{2}(?::?\d{2})?)?(?![\w:])"
        ),
        "<time>",
    ),
    # 7-40 hex with at least one digit and one letter: commit SHAs, not words.
    (re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", re.I), "<sha>"),
    # Provider request ids ("req_011Cht…", "msg_…"): they differ per call, so
    # left in they split one failure into many incidents. Only these prefixes:
    # any other long token (a leaked key) still makes the gate refuse.
    (re.compile(r"\b(?:req|request|msg|run|trace)_[A-Za-z0-9]{12,}\b"), "<id>"),
    (re.compile(r"'[^'\n]{1,200}'|\"[^\"\n]{1,200}\""), "<name>"),
    # Versioned API routes made of plain lowercase words (/v1/messages). Any
    # other absolute path can carry an owner/repo and still makes the gate refuse.
    (re.compile(r"(?<![\w.<>:/-])/v\d+(?:/[a-z_]+)+(?![\w./-])"), "<api>"),
    (
        re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|io|dev|app|net|org|ai|co|sh|cloud)\b", re.I),
        "<host>",
    ),
    # owner/repo, but not code paths (see _is_code_path) or placeholders.
    (re.compile(r"(?<![\w/<.*-])[A-Za-z0-9][\w.-]*/[\w.-]+[A-Za-z0-9](?![\w/*])"), "<repo>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<n>"),
)

_CODE_EXT = (".py", ".ts", ".tsx", ".js", ".cjs", ".mjs", ".yaml", ".yml", ".sql", ".json", ".md")
_CODE_ROOTS = ("src/", "web/", "tests/", "openspec/", "projects/", "scripts/", ".github/")

# What a redacted public text may not still contain.
_LEFTOVERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"@"),
    re.compile(r"(?<![\w<])[\w.-]+/[\w.-]+"),  # a slash pair left after redaction
    re.compile(r"\b(?=\w*\d)(?=\w*[A-Za-z])[\w-]{24,}\b"),  # keys, tokens, long ids
    re.compile(r"://"),
)


def _is_code_path(token: str) -> bool:
    return token.endswith(_CODE_EXT) or token.startswith(_CODE_ROOTS) or "*" in token


def _known_patterns(known: Iterable[str]) -> list[re.Pattern[str]]:
    # Longest first, so "acme-labs/demo-site" goes before "demo-site".
    values = sorted({k.strip() for k in known if k and len(k.strip()) >= 3}, key=len, reverse=True)
    return [re.compile(rf"(?<![\w-]){re.escape(v)}(?![\w-])", re.I) for v in values]


def redact(text: str, known: Iterable[str] = ()) -> str:
    """Replace known identifiers, then every identifier shape, with
    placeholders. Deterministic, so equal errors redact equally."""
    out = text
    for pattern in _known_patterns(known):
        out = pattern.sub("<name>", out)
    for pattern, placeholder in _SHAPES:
        if placeholder == "<repo>":
            out = pattern.sub(lambda m: m.group(0) if _is_code_path(m.group(0)) else "<repo>", out)
        else:
            out = pattern.sub(placeholder, out)
    return re.sub(r"\s+", " ", out).strip()


def redact_or_none(text: str, known: Iterable[str] = ()) -> str | None:
    """``redact``, or None when the result may still hold an identifier.

    None means: post nothing but a pointer to the private record.
    """
    known = list(known)
    out = redact(text, known)
    lowered = out.lower()
    if any(k.strip().lower() in lowered for k in known if k and len(k.strip()) >= 3):
        return None
    for pattern in _LEFTOVERS:
        for m in pattern.finditer(out):
            if pattern.pattern.startswith("(?<![\\w<])") and _is_code_path(m.group(0)):
                continue
            return None
    return out
