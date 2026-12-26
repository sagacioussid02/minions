"""The eleven merge gates (always-busy-crew autonomy spec).

Pure: inputs in, verdict out. A gate that cannot be read fails. A gate whose
data does not exist yet is ``deferred``: it does not block a shadow "would
merge", but it blocks a real merge, so task 8 cannot go live with one left.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from minions.autonomy.risk import (
    Files,
    max_risk,
    only_tests_or_docs,
    protected_hits,
    risk_floor,
    scan_secrets,
)

Mode = Literal["shadow", "on", "off"]
Outcome = Literal["would_merge", "merge", "left_for_owner"]
HOLD_LABEL = "minions:needs-approval"


def autonomy_mode(env: Mapping[str, str] | None = None) -> Mode:
    """``MINIONS_AUTONOMY``: unset is shadow, ``on`` enables, ``off`` is the kill switch."""
    raw = (env if env is not None else os.environ).get("MINIONS_AUTONOMY", "").strip().lower()
    return "on" if raw == "on" else "off" if raw == "off" else "shadow"


@dataclass(frozen=True)
class GateInputs:
    mode: Mode
    planner_risk: str
    files: Files | None
    head_sha: str | None
    reviewed_head_sha: str | None
    reviewers_approved: bool | None
    ci_conclusion: str | None
    labels: Sequence[str] | None
    owner_must_merge: bool
    freeze_active: bool | None = False
    scope_mismatch: bool | None = None  # None: no planned scope recorded yet
    scope_detail: str | None = None  # why the scope gate failed (e.g. the NOT entry hit)
    budget_ok: bool | None = None  # None: unreadable, which fails the gate
    notifier_verified: bool | None = None  # None: not read (deferred)
    consent: str | None = None  # "none" | "active" | "expired" | "paused"; None: not read
    merges_today: int | None = None  # autonomous merges this UTC day; None: not read
    daily_cap: int = 10
    notify_failed: bool | None = None  # an autonomous step's notification failed
    extra_globs: Sequence[str] = ()
    # A person's "Request changes" on GitHub this head hasn't answered, and a
    # live question that holds this PR (question-overlays D2). None: unread,
    # which fails the gate.
    changes_requested: bool | None = False
    held_by_question: bool | None = False


@dataclass(frozen=True)
class Gate:
    name: str
    passed: bool
    detail: str
    deferred: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "deferred": self.deferred,
        }


@dataclass
class Verdict:
    outcome: Outcome
    effective_risk: str
    gates: list[Gate] = field(default_factory=list)

    @property
    def failed(self) -> list[Gate]:
        return [g for g in self.gates if not g.passed and not g.deferred]


def evaluate(i: GateInputs) -> Verdict:
    files = i.files
    gates: list[Gate] = []

    # 1. effective risk is low or medium (floor never lowers the planner's label)
    if files is None:
        risk = "high"
        gates.append(Gate("risk", False, "changed files unreadable"))
    else:
        floor, why = risk_floor(
            files,
            scope_mismatch=bool(i.scope_mismatch),
            extra_globs=i.extra_globs,
        )
        risk = max_risk(i.planner_risk, floor)
        gates.append(
            Gate(
                "risk",
                risk != "high",
                f"{risk} (planner {i.planner_risk}, floor {floor}: {why[0]})",
            )
        )

    # 2. no protected path
    if files is None:
        gates.append(Gate("protected_paths", False, "changed files unreadable"))
    else:
        hits = protected_hits(files, i.extra_globs)
        gates.append(Gate("protected_paths", not hits, hits[0] if hits else "none"))

    # 3. no scope mismatch
    if i.scope_mismatch is None and risk == "low" and files and only_tests_or_docs(files):
        # Dec 25 (#656): no tenant task carried a planned file list, so in
        # `on` mode this deferred gate blocked every merge. A PR that changes
        # only tests and docs can't change what the product does, so with no
        # plan the reviewed diff is its scope. Source code is different: a
        # small change is not an authorized one (GPT Sol audit Finding 2), so
        # an unplanned source change stays unknown and a live merge waits for
        # the owner (who gets the merge ask).
        gates.append(
            Gate("scope", True, "no planned scope recorded; tests and docs only, so the diff is it")
        )
    elif i.scope_mismatch is None:
        detail = "no planned scope recorded"
        if risk == "low":
            detail += "; it changes source code, which needs a planned file list to merge alone"
        gates.append(Gate("scope", True, detail, deferred=True))
    else:
        detail = "ok" if not i.scope_mismatch else (i.scope_detail or "mismatch")
        gates.append(Gate("scope", not i.scope_mismatch, detail))

    # 4. CI succeeded
    gates.append(Gate("ci", i.ci_conclusion == "success", str(i.ci_conclusion or "unknown")))

    # 5. every assigned reviewer approved the current head SHA
    on_sha = bool(i.head_sha) and i.head_sha == i.reviewed_head_sha
    if i.reviewers_approved is None or not i.head_sha:
        gates.append(Gate("reviewers_on_sha", False, "reviews or head SHA unreadable"))
    else:
        gates.append(
            Gate(
                "reviewers_on_sha",
                bool(i.reviewers_approved) and on_sha,
                "approved on this SHA"
                if on_sha and i.reviewers_approved
                else "no approval on this SHA",
            )
        )

    # 6. no hold label and the owner is not required to merge
    if i.labels is None:
        gates.append(Gate("owner_hold", False, "labels unreadable"))
    elif i.changes_requested is None or i.held_by_question is None:
        gates.append(Gate("owner_hold", False, "reviews or questions unreadable"))
    elif i.changes_requested:
        gates.append(Gate("owner_hold", False, "changes requested on GitHub"))
    elif i.held_by_question:
        gates.append(Gate("owner_hold", False, "a live question about this PR holds it"))
    else:
        held = HOLD_LABEL in i.labels or i.owner_must_merge
        gates.append(Gate("owner_hold", not held, "owner must merge" if held else "none"))

    # 7. no merge freeze
    if i.freeze_active is None:
        gates.append(Gate("freeze", False, "freeze state unreadable"))
    else:
        gates.append(Gate("freeze", not i.freeze_active, "frozen" if i.freeze_active else "none"))

    # 8. autonomy is on for the project: the kill switch is not off, the owner's
    # consent is active, and the project is under its daily merge cap. Shadow
    # records "would merge" whatever the consent, so there the gate is
    # informational (deferred); a real merge needs it to pass.
    if i.mode == "off":
        gates.append(Gate("autonomy", False, "kill switch is off"))
    elif i.consent is None:
        gates.append(Gate("autonomy", False, f"mode {i.mode}, consent unread", deferred=True))
    else:
        capped = i.merges_today is not None and i.merges_today >= i.daily_cap
        unread = i.merges_today is None and i.mode == "on"
        ok = i.consent == "active" and not capped and not unread
        detail = f"mode {i.mode}, consent {i.consent}"
        if capped:
            detail += f", daily cap of {i.daily_cap} merges reached"
        elif unread:
            detail += ", merges today unreadable"
        gates.append(Gate("autonomy", ok, detail, deferred=i.mode == "shadow" and not ok))

    # 9. budget ok and the operator cohort cap not reached
    if i.budget_ok is None:
        gates.append(Gate("budget", False, "budget state could not be read"))
    else:
        gates.append(
            Gate(
                "budget", i.budget_ok, "ok" if i.budget_ok else "over a budget or the operator cap"
            )
        )

    # 10. no secret pattern in the diff
    if files is None:
        gates.append(Gate("secret_scan", False, "changed files unreadable"))
    else:
        classes, why_not = scan_secrets(files)
        if classes is None:
            gates.append(Gate("secret_scan", False, why_not or "unreadable"))
        else:
            gates.append(Gate("secret_scan", not classes, ", ".join(classes) or "clean"))

    # 11. the owner's notifier is proven and the last step's notification landed
    # (informational in shadow, required to merge)
    if i.notifier_verified is None or i.notify_failed is None and i.mode == "on":
        gates.append(Gate("notifier", False, "not read", deferred=True))
    else:
        ok = bool(i.notifier_verified) and not i.notify_failed
        detail = (
            "proven"
            if ok
            else "the last notification failed; merges wait for one to be delivered"
            if i.notifier_verified
            else "no test notification delivered yet"
        )
        gates.append(Gate("notifier", ok, detail, deferred=i.mode == "shadow" and not ok))

    if i.mode == "on":
        # A live merge needs every gate known. Say which one wasn't, so the
        # ledger and the owner's ask name the reason instead of nothing.
        gates = [
            Gate(g.name, False, f"{g.detail} (not known, so a live merge waits)")
            if g.deferred
            else g
            for g in gates
        ]
    verdict = Verdict("left_for_owner", risk, gates)
    blocked = bool(verdict.failed)
    if not blocked and i.mode == "shadow":
        verdict.outcome = "would_merge"
    elif not blocked and i.mode == "on":
        verdict.outcome = "merge"
    return verdict
