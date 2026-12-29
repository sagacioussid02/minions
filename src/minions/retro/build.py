"""Deterministic retro lines and lesson candidates (company-knowledge K-4).

Only receipts the terminal close already binds go in. Every line and every
lesson candidate cites receipt ids; anything without one is not written. A
model may word a lesson later, but never adds a source or a claim.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from minions.retro.model import MAX_LESSONS_PER_SEAT, LessonCandidate, RetroLine


@dataclass(frozen=True)
class RunInput:
    """One engineer run of this sprint, by its run receipt."""

    receipt_id: str
    task_id: str | None
    seat: str = "engineer"
    # "merged" | "open" | "closed" | "skipped" | "unknown"
    state: str = "unknown"
    reason_code: str | None = None


@dataclass(frozen=True)
class MergeInput:
    pr_number: int
    receipt_id: str
    merge_sha: str | None = None


@dataclass(frozen=True)
class RevertInput:
    """A rollback linked to one of this sprint's merges. ``state`` is
    ``merged`` only with proof that the reversal itself merged; a filed
    rollback proposal is ``proposed``; anything unprovable is
    ``unverified``."""

    pr_number: int
    receipt_id: str
    state: str = "unverified"


@dataclass(frozen=True)
class PreflightInput:
    receipt_id: str
    # The failed step when a structured record names it, else "unrecorded".
    step: str = "unrecorded"


@dataclass(frozen=True)
class OwnerAnswer:
    receipt_id: str
    revision: str
    thumbs: dict[str, str] = field(default_factory=dict)
    answered_at: datetime | None = None


@dataclass(frozen=True)
class RetroInputs:
    terminal_receipt_id: str
    runs: Sequence[RunInput] = ()
    merges: Sequence[MergeInput] = ()
    reverts: Sequence[RevertInput] = ()
    preflight: Sequence[PreflightInput] = ()
    floor_ids: Sequence[str] = ()
    lead_ids: Sequence[str] = ()
    owner_answer: OwnerAnswer | None = None
    # Source -> "read" | "unverified" | "not_applicable".
    sources: dict[str, str] = field(default_factory=dict)


def _line(text: str, ids: Sequence[str]) -> RetroLine | None:
    kept = sorted({i for i in ids if i})
    return RetroLine(text=text, receipt_ids=kept) if kept else None


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def owner_lines(answer: OwnerAnswer) -> list[RetroLine]:
    if not answer.thumbs:
        return []
    up = sum(1 for v in answer.thumbs.values() if v == "up")
    down = sum(1 for v in answer.thumbs.values() if v == "down")
    line = _line(
        f"The owner's sprint review gave {up} thumbs up and {down} thumbs down.",
        [answer.receipt_id],
    )
    return [line] if line else []


def build_lines(inputs: RetroInputs) -> list[RetroLine]:
    lines: list[RetroLine | None] = []
    merged = [m for m in inputs.merges if m.receipt_id]
    if merged:
        lines.append(
            _line(
                f"{_plural(len(merged), 'PR', 'PRs')} merged in the sprint window.",
                [m.receipt_id for m in merged],
            )
        )
    by_code: dict[str, list[str]] = defaultdict(list)
    for r in inputs.runs:
        if r.state == "skipped" and r.receipt_id:
            by_code[r.reason_code or "unspecified"].append(r.receipt_id)
    for code in sorted(by_code):
        ids = by_code[code]
        lines.append(_line(f"{_plural(len(ids), 'run', 'runs')} ended without a PR: {code}.", ids))
    reverted = [r for r in inputs.reverts if r.receipt_id and r.state == "merged"]
    if reverted:
        lines.append(
            _line(
                f"{_plural(len(reverted), 'merged PR was', 'merged PRs were')} reverted.",
                [r.receipt_id for r in reverted],
            )
        )
    proposed = [r for r in inputs.reverts if r.receipt_id and r.state == "proposed"]
    if proposed:
        lines.append(
            _line(
                f"A rollback was proposed for {_plural(len(proposed), 'merged PR', 'merged PRs')}"
                " and has not merged.",
                [r.receipt_id for r in proposed],
            )
        )
    steps: dict[str, list[str]] = defaultdict(list)
    for p in inputs.preflight:
        if p.receipt_id:
            steps[p.step].append(p.receipt_id)
    for step in sorted(steps):
        ids = steps[step]
        lines.append(
            _line(f"Preflight failed at step {step} {_plural(len(ids), 'time', 'times')}.", ids)
        )
    if inputs.floor_ids:
        lines.append(_line("The sprint floor was recorded at close.", inputs.floor_ids))
    if inputs.lead_ids:
        lines.append(_line("The lead's close review was recorded.", inputs.lead_ids))
    out = [ln for ln in lines if ln is not None]
    if inputs.owner_answer is not None:
        out.extend(owner_lines(inputs.owner_answer))
    return out


def build_lessons(inputs: RetroInputs) -> list[LessonCandidate]:
    """At most :data:`MAX_LESSONS_PER_SEAT` candidates per seat, grouped by
    seat and cause, most frequent first, each with its receipt ids."""
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    texts: dict[tuple[str, str], str] = {}
    for r in inputs.runs:
        if r.state == "skipped" and r.receipt_id:
            key = (r.seat, f"skip:{r.reason_code or 'unspecified'}")
            groups[key].append(r.receipt_id)
            texts[key] = f"Runs ended without a PR because of {r.reason_code or 'unspecified'}."
    for p in inputs.preflight:
        if p.receipt_id:
            key = ("engineer", f"preflight:{p.step}")
            groups[key].append(p.receipt_id)
            texts[key] = f"Preflight failed at step {p.step}."
    for rv in inputs.reverts:
        if rv.receipt_id and rv.state == "merged":
            key = ("reviewer", "revert")
            groups[key].append(rv.receipt_id)
            texts[key] = "A merged change was reverted after review."
    answer = inputs.owner_answer
    if answer is not None and answer.receipt_id:
        for task_id, thumb in sorted(answer.thumbs.items()):
            if thumb == "down":
                key = ("po", "owner_thumbs_down")
                groups[key].append(f"{answer.receipt_id}#{task_id}")
                texts[key] = "The owner gave orders a thumbs down at review."
    per_seat: dict[str, list[LessonCandidate]] = defaultdict(list)
    for (seat, cause), ids in groups.items():
        kept = sorted(set(ids))
        if not kept:
            continue
        per_seat[seat].append(
            LessonCandidate(
                seat=seat, cause=cause, text=texts[(seat, cause)], count=len(ids), receipt_ids=kept
            )
        )
    out: list[LessonCandidate] = []
    for seat in sorted(per_seat):
        ranked = sorted(per_seat[seat], key=lambda c: (-c.count, c.cause))
        out.extend(ranked[:MAX_LESSONS_PER_SEAT])
    return out
