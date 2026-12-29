"""The content fingerprint of one refresh's evidence (company-knowledge K-2).

A digest of what the collectors found, never of when they looked:

* every fact's domain, subject, value, classification, kind, evidence type,
  source, locator (issue and PR numbers included), digest and sensitivity;
* each collector's read flag, gap and bounds;
* the stable source revisions: the analyzed SHA, the approved direction's id
  and version, and a content hash of the configured roster.

Observation times and the time GitHub was read are left out. Ordering is
canonical, so the same evidence always fingerprints the same, and "same
counts" is not "same input": issue #3 closing and #4 opening changes it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from minions.intelligence.versioning import DomainRead


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str, separators=(",", ":"))


def roster_hash(roster: Mapping[str, str] | None) -> str | None:
    """A content hash of the configured team, or None when it was not read."""
    if roster is None:
        return None
    return hashlib.sha256(_canon(sorted(roster.items())).encode()).hexdigest()


def evidence_fingerprint(
    reads: Sequence[DomainRead],
    *,
    analyzed_sha: str,
    direction_revision: str | None,
    roster_digest: str | None,
) -> str:
    payload: list[Any] = [
        "k2-v1",
        {"sha": analyzed_sha, "direction": direction_revision, "roster": roster_digest},
    ]
    for r in sorted(reads, key=lambda r: r.domain):
        facts = sorted(
            _canon(
                [
                    d.domain,
                    d.subject,
                    d.value,
                    d.classification,
                    d.kind,
                    d.evidence_type,
                    d.source,
                    dict(d.locator),
                    d.digest,
                    d.sensitivity,
                ]
            )
            for d in r.facts
        )
        payload.append([r.domain, r.read, r.gap, _canon(dict(r.bounds)), facts])
    return hashlib.sha256(_canon(payload).encode()).hexdigest()


__all__ = ["evidence_fingerprint", "roster_hash"]
