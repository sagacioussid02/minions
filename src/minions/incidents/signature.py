"""Error signatures: one stable key per kind of failure (self-healing-ops D2).

Two failures share a signature when they are the same bug: the same job kind
and the same error once every identifier is replaced. Signatures key the
incident (one open incident per signature), so they must not depend on which
tenant, project, commit or time the error happened to name.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from minions.incidents.redaction import redact

MAX_TEXT = 240


@dataclass(frozen=True)
class Signature:
    kind: str
    text: str  # the redacted error, safe to show in public
    hash: str  # 12 hex chars; the incident key


def signature(kind: str, error: str | None) -> Signature:
    """The signature of a job ``kind`` failing with ``error``."""
    text = redact(error or "(no error text)")
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 1].rstrip() + "…"
    digest = hashlib.sha256(f"{kind}:{text}".encode()).hexdigest()[:12]
    return Signature(kind=kind, text=text, hash=digest)
