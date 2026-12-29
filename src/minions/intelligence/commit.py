"""Commit Beta's first intelligence baseline with its starting snapshot.

beta-project-intelligence I-2: an enrolled project's weekly planning is held
until Alpha closes, so the 0045 starting snapshot (``project_baselines``),
whose only writer today is weekly planning, would never be written. Beta
writes it here, through the same ``capture_from_profile`` path and from the
same pinned evidence, in ONE transaction with the first intelligence
baseline: both commit or neither does.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from minions.baseline.capture import capture_from_profile
from minions.baseline.store import BaselineStoreLike
from minions.intelligence.model import Baseline, Fact, Score
from minions.intelligence.store import IntelligenceStoreLike


def commit_first_baseline(
    conn: Any,
    *,
    intelligence: IntelligenceStoreLike,
    snapshots: BaselineStoreLike,
    manifest: Any,
    profile: Any,
    baseline: Baseline,
    facts: Sequence[Fact] = (),
    scores: Sequence[Score] = (),
    head_sha: str | None = None,
) -> Baseline:
    """Write the snapshot, the baseline and its current pointer through
    ``conn``. Commits nothing itself and raises on any failure, so the
    caller's rollback leaves neither behind and the startup operation is
    reconciled."""
    if baseline.version != 1:
        raise ValueError("the first baseline of a generation is version 1")
    capture_from_profile(
        snapshots,
        manifest,
        profile,
        head_sha=head_sha or baseline.repo_sha,
        generation=baseline.generation,
        project_id=baseline.project_id,
        conn=conn,
    )
    linked = baseline.model_copy(update={"snapshot_project": manifest.name})
    intelligence.insert_version(linked, facts, scores, conn=conn)
    if not intelligence.promote(linked, expected_baseline_id=None, conn=conn):
        raise RuntimeError("this generation already has a current baseline")
    return linked
