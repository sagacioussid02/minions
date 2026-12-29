"""Merge requirements and the chain (engineer-loop D3).

A PR merges when its requirements are met: the peer (when there is a peer
pass), QA, the self-verification and the merge permission. The review loop
records them on the engineer run each sweep, with what the PR waits on, and
the run mirror turns each step into an event on the sprint task's run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from minions.engineer.peer import PEER_ROLE

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord, PRReviewerAssignment

ORDER = ("peer", "qa", "verification", "permission")
SHADOW_GATES = frozenset({"peer", "verification"})


@dataclass(frozen=True)
class Requirement:
    name: str
    met: bool | None  # None: not decided yet
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "met": self.met, "detail": self.detail}


def _reviewer(record: EngineerRunRecord, role: str) -> PRReviewerAssignment | None:
    return next((r for r in record.reviewers if r.role == role), None)


def _review(name: str, r: PRReviewerAssignment) -> Requirement:
    if r.status == "approved":
        return Requirement(name, True, f"{r.display_name} approved")
    if r.status == "changes_requested":
        return Requirement(name, False, f"{r.display_name} requested changes")
    if r.status == "commented":
        return Requirement(name, False, f"{r.display_name} commented without approving")
    return Requirement(name, None, f"{r.display_name} has not reviewed yet")


def merge_requirements(
    record: EngineerRunRecord,
    *,
    head_sha: str | None,
    mode: str,
    permit: tuple[bool, str] | None = None,
) -> list[Requirement]:
    """What the PR needs to merge, in order. ``permit`` is the merge permit's
    (allowed, reason) when it was asked this sweep. With the mode ``off`` the
    requirements are the ones that existed before the loop: QA and permission."""
    out: list[Requirement] = []
    peer = _reviewer(record, PEER_ROLE) if mode != "off" else None
    if peer is not None:
        out.append(_review("peer", peer))
    qa = _reviewer(record, "qa_engineer")
    out.append(_review("qa", qa) if qa else Requirement("qa", None, "QA is not assigned yet"))
    if mode != "off":
        if head_sha and record.verified_head_sha == head_sha:
            ok = bool(record.verification_ok)
            detail = (
                "the pushed code verifies"
                if ok
                else "self-verification: " + "; ".join(record.verification_contradictions[:3])
            )
            out.append(Requirement("verification", ok, detail))
        else:
            out.append(
                Requirement("verification", None, "self-verification has not run on the head")
            )
    if permit is not None:
        allowed, reason = permit
        out.append(Requirement("permission", allowed, reason or "the settings allow the merge"))
    elif record.merge_refused_by:
        out.append(
            Requirement("permission", False, record.merge_blocked_reason or "left for the owner")
        )
    else:
        out.append(Requirement("permission", None, "checked when the PR is ready to merge"))
    return out


def waiting_on(reqs: list[Requirement], *, held: bool) -> str | None:
    """What the PR waits on: a question that holds it, else the first
    requirement not met."""
    if held:
        return "an open question holds this PR"
    first = next((r for r in reqs if r.met is not True), None)
    return first.detail if first else None


def shadow_would_block(reqs: list[Requirement]) -> str | None:
    """In shadow mode: what the new gates would have blocked."""
    would = [r.detail for r in reqs if r.name in SHADOW_GATES and r.met is False]
    return "; ".join(would) or None


def chain_events(record: EngineerRunRecord) -> list[tuple[str, str, str]]:
    """The task's steps so far as (key, step, text). Keys are stable, so the
    mirror writes each step once."""
    out: list[tuple[str, str, str]] = []
    if record.pr_url:
        out.append(("pr", "pr.opened", f"PR opened: {record.pr_url}"))
    for r in record.reviewers:
        if r.verdict:
            seat = f"{r.display_name} ({r.agent_id})"
            note = " (advisory)" if r.advisory else ""
            out.append(
                (
                    f"review:{record.review_round}:{r.role}:{r.verdict}",
                    "review",
                    f"{seat}: {r.verdict}{note}",
                )
            )
    for qid in record.design_question_ids:
        out.append((f"dq:{qid}", "design_question.asked", "design question to the PE"))
    for qid in record.design_answered_ids:
        out.append((f"dqa:{qid}", "design_question.answered", "the PE answered"))
    if record.verified_head_sha:
        sha = record.verified_head_sha
        ok = bool(record.verification_ok)
        text = (
            f"verified {sha[:7]}"
            if ok
            else f"verification contradicted {sha[:7]}: "
            + "; ".join(record.verification_contradictions[:2])
        )
        out.append((f"verify:{sha}:{ok}", "verification", text))
    if record.requirements:
        state = ",".join(f"{r.get('name')}={r.get('met')}" for r in record.requirements)
        text = "; ".join(
            f"{r.get('name')}: {'met' if r.get('met') is True else 'not met' if r.get('met') is False else 'pending'}"
            for r in record.requirements
        )
        out.append((f"req:{state}", "requirements", text))
    if record.conflict_resolved_sha:
        out.append(
            (
                f"conflict:{record.conflict_resolved_sha}",
                "conflict_resolved",
                "the crew merged main",
            )
        )
    if record.conflict_question_id:
        out.append(
            (
                f"conflict_q:{record.conflict_question_id}",
                "conflict_escalated",
                "a conflict the crew could not resolve went to the owner",
            )
        )
    handoff = record.owner_action_handoff
    if handoff:
        why = str(handoff.get("reason") or "left for you")
        out.append(
            (f"owner_action:{handoff.get('action')}", "handoff", f"left for the owner: {why}")
        )
    if record.owner_must_merge:
        reason = record.merge_blocked_reason or "the settings leave it to the owner"
        out.append((f"handoff:{reason}", "handoff", f"left for the owner: {reason}"))
    if record.pr_state == "merged" or record.review_status == "merged":
        out.append(("merged", "merged", "PR merged"))
    return out
