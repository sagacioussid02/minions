"""Cutting the next intelligence version (beta-project-intelligence I-2, I-3).

Pure functions over what the store holds and what collectors returned:

- :func:`next_version` cuts one complete snapshot. Facts from domains that
  were read are fresh. Facts from domains that were not read are copied
  forward with their original source revision and observed time, and marked
  stale. A fact whose source has moved on since it was observed is stale too.
  An owner dispute recorded against the previous version marks the matching
  fact ``contested`` in this version; the previous version is never touched.
  If the inputs' fingerprint is unchanged and nothing was disputed, no
  version is cut (no model call, no new row).
- :func:`compare` measures improvement between a generation's first version
  and a later one, per dimension, only under the same rubric version.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from minions.intelligence.model import Baseline, Classification, Fact, FactKind, Score

#: The locator key that names the source a fact came from (checkout,
#: github_checks, deployments, owner_goals, settings, roster, ...).
SOURCE_KEY = "source"


@dataclass(frozen=True)
class FactDraft:
    """A collector's finding, before it belongs to a version."""

    domain: str
    subject: str
    value: Any
    classification: Classification
    kind: FactKind
    evidence_type: str
    source: str
    source_revision: str | None
    observed_at: datetime
    locator: Mapping[str, Any] = field(default_factory=dict)
    digest: str | None = None
    sensitivity: Literal["normal", "restricted"] = "normal"


@dataclass(frozen=True)
class DomainRead:
    """One collector's result for one domain."""

    domain: str
    read: bool
    facts: tuple[FactDraft, ...] = ()
    gap: str = ""
    # What the collector looked at and left out (depth, file caps, skips),
    # recorded on the version so a reader can tell "absent" from "not read".
    bounds: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Dispute:
    """An append-only owner adjudication against a fact of the previous version."""

    fact_id: str
    reason: str


def _key(f: Fact) -> tuple[str, str]:
    return (f.domain, f.subject)


def next_version(
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
    previous: Baseline | None,
    previous_facts: Sequence[Fact],
    reads: Sequence[DomainRead],
    source_revisions: Mapping[str, str | None],
    input_fingerprint: str,
    repo_sha: str | None,
    disputes: Sequence[Dispute] = (),
    operation_id: str | None = None,
    rubric_version: str | None = None,
    now: datetime,
) -> tuple[Baseline, list[Fact]] | None:
    """The next complete version, or None when nothing changed."""
    if previous is not None and previous.input_fingerprint == input_fingerprint and not disputes:
        return None
    version = 1 if previous is None else previous.version + 1
    baseline_id = str(uuid4())

    facts: list[Fact] = []
    read_domains = {r.domain for r in reads if r.read}
    gaps = {r.domain: r.gap or f"{r.domain} could not be read" for r in reads if not r.read}
    for r in reads:
        if not r.read:
            continue
        for d in r.facts:
            if d.domain != r.domain:
                raise ValueError(f"a {d.domain} fact came from the {r.domain} collector")
            facts.append(
                Fact(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    generation=generation,
                    baseline_id=baseline_id,
                    domain=d.domain,
                    subject=d.subject,
                    value=d.value,
                    classification=d.classification,
                    kind=d.kind,
                    evidence_type=d.evidence_type,
                    locator={**dict(d.locator), SOURCE_KEY: d.source},
                    digest=d.digest,
                    source_revision=d.source_revision,
                    observed_at=d.observed_at,
                    stale=False,
                    sensitivity=d.sensitivity,
                )
            )

    # Copy forward every previous fact whose domain was not re-read.
    for old in previous_facts:
        if old.domain in read_domains:
            continue
        source = str(old.locator.get(SOURCE_KEY, ""))
        moved = source in source_revisions and source_revisions[source] != old.source_revision
        facts.append(
            old.model_copy(
                update={
                    "id": str(uuid4()),
                    "baseline_id": baseline_id,
                    "stale": old.stale or old.domain in gaps or moved,
                }
            )
        )

    # Apply disputes against the previous version, in this version only.
    disputed = {_key(f) for f in previous_facts if any(d.fact_id == f.id for d in disputes)}
    if disputed:
        facts = [
            f.model_copy(update={"classification": "contested"}) if _key(f) in disputed else f
            for f in facts
        ]

    stale_domains = sorted({f.domain for f in facts if f.stale} - set(gaps))
    reasons = [gaps[d] for d in sorted(gaps)] + [
        f"{d}: its source changed since it was last read" for d in stale_domains
    ]
    disposition: Literal["verified", "partial", "failed"]
    if (reads and not read_domains) or not facts:
        # Collectors ran and none could read, or nothing is known at all.
        disposition = "failed"
    elif reasons:
        disposition = "partial"
    else:
        disposition = "verified"
    coverage = {
        **{f.domain: "carried" for f in facts},
        **dict.fromkeys(sorted(read_domains), "read"),
        **dict.fromkeys(stale_domains, "stale"),
        **dict.fromkeys(sorted(gaps), "stale"),
    }
    baseline = Baseline(
        tenant_id=tenant_id,
        project_id=project_id,
        generation=generation,
        id=baseline_id,
        version=version,
        repo_sha=repo_sha,
        operation_id=operation_id,
        input_fingerprint=input_fingerprint,
        snapshot_project=previous.snapshot_project if previous else None,
        sources=[{"kind": k, "revision": v} for k, v in sorted(source_revisions.items())]
        + [
            {"collector": r.domain, "bounds": dict(r.bounds)}
            for r in sorted(reads, key=lambda r: r.domain)
            if r.bounds
        ],
        disposition=disposition,
        disposition_reasons=reasons,
        rubric_version=rubric_version,
        coverage=coverage,
        created_at=now,
    )
    return baseline, facts


Trend = Literal["improved", "regressed", "unchanged", "unknown"]


def compare(first: Iterable[Score], later: Iterable[Score]) -> dict[str, Trend]:
    """Per dimension, how ``later`` compares with ``first``.

    Only scores of the same rubric version compare; a dimension that is
    ``unknown`` or ``n/a`` on either side, or missing, is ``unknown``."""
    a = {s.dimension: s for s in first}
    b = {s.dimension: s for s in later}
    out: dict[str, Trend] = {}
    for dim in sorted(set(a) | set(b)):
        x, y = a.get(dim), b.get(dim)
        if (
            x is None
            or y is None
            or x.rubric_version != y.rubric_version
            or x.score is None
            or y.score is None
        ):
            out[dim] = "unknown"
        elif y.score > x.score:
            out[dim] = "improved"
        elif y.score < x.score:
            out[dim] = "regressed"
        else:
            out[dim] = "unchanged"
    return out


__all__ = [
    "SOURCE_KEY",
    "DomainRead",
    "Dispute",
    "FactDraft",
    "Trend",
    "compare",
    "next_version",
]
