"""Autonomy pass: run the gates over crew-approved PRs and write the ledger.

Never merges itself: there is no merge call in this module (a test asserts it).
When the gates say ``merge`` it hands the PR to the ``act`` callback
(``autonomy/act.py``), which writes the ledger first, merges, then tells the
owner. With no ``act``, a ``merge`` verdict is downgraded to left for the owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.gates import HOLD_LABEL, Gate, GateInputs, Mode, evaluate
from minions.autonomy.hold import hold_pr
from minions.autonomy.ledger import ledger_entry
from minions.autonomy.risk import not_violations, scope_mismatch
from minions.crews.api_surface import is_test_related_path
from minions.crews.engineer_runs_store import EngineerRunRecord, owner_only_held
from minions.questions.merge_ask import changes_requested
from minions.settings.derive import ConsentRead

logger = logging.getLogger(__name__)


@dataclass
class ShadowReport:
    checked: int = 0
    would_merge: int = 0
    left_for_owner: int = 0
    merged: int = 0
    skipped: int = 0
    errors: int = 0

    def line(self) -> str:
        return (
            f"{self.checked} PR(s) checked: {self.merged} merged, {self.would_merge} would merge, "
            f"{self.left_for_owner} left for the owner, {self.errors} unreadable"
        )


def deleted_test_files(files: Any) -> list[str]:
    """Hold findings for files this PR deletes that are test-related.

    A deletion is only visible here, in the PR's file list: an entry
    with status ``removed`` whose path is a test path or a test config
    file (claims task 2, design D2 — test config counted per the
    red-team adaptation in ``api_surface.is_test_related_path``), or a
    ``renamed`` entry whose source is a test path and whose destination
    is not. Removed non-test, non-config files are not findings.
    """
    if not files:
        return []
    out: list[str] = []
    for f in files:
        status = str(f.get("status", ""))
        if status == "removed":
            path = str(f.get("filename", ""))
            if path and is_test_related_path(path):
                out.append(f"test file deleted: {path}")
        elif status == "renamed":
            # Renaming a test file to a non-test path deletes the test file
            # just as surely as removing it (audit Finding 1 semantics).
            prev = str(f.get("previous_filename") or "")
            path = str(f.get("filename", ""))
            if prev and is_test_related_path(prev) and not is_test_related_path(path):
                out.append(f"test file deleted: {prev} (renamed to {path})")
    return out


def shadow_pass(
    *,
    tenant_id: str,
    records: list[EngineerRunRecord],
    open_github: Callable[[str], Any],
    planner_risk: Callable[[str], str],
    save: Callable[[EngineerRunRecord], Any],
    record_activity: Callable[[ActivityEntry], None],
    mode: Mode,
    extra_globs: Callable[[str], list[str]] = lambda _p: [],
    budget_ok: Callable[[str], bool | None] = lambda _p: None,
    # A ConsentRead (task 5) or, from older callers, a bare state string.
    # A ConsentRead's gate_state is what the gates see: only a *saved*
    # active record reads as "active", so derived/unreadable fail closed
    # in live mode while shadow verdicts still compute.
    consent: Callable[[str], ConsentRead | str | None] = lambda _p: None,
    notifier_verified: Callable[[str], bool | None] = lambda _p: None,
    frozen: Callable[[str], bool | None] = lambda _p: False,
    notify_failed: Callable[[str], bool | None] = lambda _p: None,
    merges_today: Callable[[str], int | None] = lambda _p: None,
    daily_cap: Callable[[str], int] = lambda _p: 10,
    planned_files: Callable[[EngineerRunRecord], list[str] | None] = lambda _r: None,
    # work-orders D6: the task's payload["work_order"] dict, sibling to
    # planned_files. Its "files" are the planned scope when planned_files
    # has none; its NOT fields are enforced below.
    planned_work_order: Callable[[EngineerRunRecord], dict[str, Any] | None] = lambda _r: None,
    # An ApiSurfaceDiff for the PR, when the caller has one. None (the
    # default: the autonomy pass does not compute one) skips the
    # not_symbols half — a symbol removal is never guessed.
    api_diff: Callable[[EngineerRunRecord], Any | None] = lambda _r: None,
    act: Callable[[EngineerRunRecord, Any, Any, Any], str] | None = None,
    merge_permit: Callable[[EngineerRunRecord, str], Any] | None = None,
    # Beta design rule 4: a PR the gates leave for the owner, but that is
    # otherwise ready (built, reviewed on its head, green), becomes the
    # owner's merge ask. Best effort; never changes the verdict.
    ask_owner: Callable[[EngineerRunRecord, Any, Any], None] | None = None,
    # A live question that holds this PR or its plan (question-overlays D2).
    held: Callable[[EngineerRunRecord], bool | None] = lambda _r: False,
) -> ShadowReport:
    report = ShadowReport()
    for rec in records:
        if rec.pr_state not in (None, "open") or rec.pr_number is None or rec.dry_run:
            continue
        if rec.review_status != "crew_approved":
            report.skipped += 1
            continue
        try:
            gh = open_github(rec.project)
            if gh is None:
                raise RuntimeError("no GitHub client")
            with gh:
                number = rec.pr_number
                pr = gh.get_pull_request(number)
                files = _safe(gh.list_pull_request_files, number, per_page=100)
                ci, _ = _safe(gh.get_pr_check_status, number) or (None, None)
            planned = _safe(planned_files, rec)
            order = _safe(planned_work_order, rec)
            if planned is None and isinstance(order, dict):
                order_files = order.get("files")
                if isinstance(order_files, list) and order_files:
                    planned = [str(f) for f in order_files]
            diff = _safe(api_diff, rec)
            violations = not_violations(
                order if isinstance(order, dict) else None,
                files,
                removed=getattr(diff, "removed", None),
            )
            mismatch = scope_mismatch(planned, files)
            # Deleted test files (claims task 2, D2) are a finding of
            # the same kind as a NOT violation: one home, one hold.
            hold_reasons = [*violations, *deleted_test_files(files)]
            if hold_reasons:
                mismatch = True
                # Same hold the assertion guard uses (#620): the
                # needs-approval label + a comment naming the NOT entry
                # or the deleted test file. Skipped when the label is
                # already on the PR, so a later pass does not comment again.
                if HOLD_LABEL not in list(pr.labels or []):
                    hold_pr(gh, number, hold_reasons)
            raw_consent = _safe(consent, rec.project)
            if isinstance(raw_consent, ConsentRead):
                # Record the read state on the run record (D1): the stop,
                # when it comes, names saved / derived / unreadable.
                rec.consent_read_state = raw_consent.record_state
                consent_value: str | None = raw_consent.gate_state
            else:
                consent_value = raw_consent
            verdict = evaluate(
                GateInputs(
                    mode=mode,
                    planner_risk=planner_risk(rec.decision_id),
                    files=files,
                    head_sha=pr.head_sha,
                    reviewed_head_sha=rec.reviewed_head_sha,
                    reviewers_approved=bool(rec.reviewers)
                    and all(r.status == "approved" for r in rec.reviewers),
                    ci_conclusion=ci,
                    labels=list(pr.labels),
                    # Repair B round 5 (Dot): an owner-only handoff at this
                    # head holds the merge like owner_must_merge does.
                    owner_must_merge=owner_only_held(rec, pr.head_sha),
                    budget_ok=_safe(budget_ok, rec.project),
                    consent=consent_value,
                    notifier_verified=_safe(notifier_verified, rec.project),
                    freeze_active=_safe(frozen, rec.project),
                    notify_failed=_safe(notify_failed, rec.project),
                    merges_today=_safe(merges_today, rec.project) if mode == "on" else None,
                    daily_cap=_safe(daily_cap, rec.project) or 10,
                    scope_mismatch=mismatch,
                    scope_detail="; ".join(hold_reasons) if hold_reasons else None,
                    extra_globs=extra_globs(rec.project),
                    changes_requested=changes_requested(rec, pr.head_sha),
                    held_by_question=_safe(held, rec),
                )
            )
        except Exception:  # noqa: BLE001 — an unreadable PR is skipped, never merged
            logger.warning("autonomy shadow check failed for %s", rec.decision_id, exc_info=True)
            report.errors += 1
            continue
        if merge_permit is not None:
            # The project's settings (project-settings D3): checked with the
            # effective risk the gates computed. A refusal keeps it for the owner.
            try:
                permit = merge_permit(rec, verdict.effective_risk)
                allowed, why = bool(permit.allowed), str(permit.reason)
            except Exception:  # noqa: BLE001 - unreadable settings never allow a merge
                logger.warning("settings check failed for %s", rec.decision_id, exc_info=True)
                allowed, why = False, "project settings could not be read"
            verdict.gates.append(Gate("settings", allowed, why))
            if not allowed:
                verdict.outcome = "left_for_owner"
        report.checked += 1
        if verdict.outcome == "merge":
            if act is None:
                verdict.outcome = "left_for_owner"  # never record a merge nothing performed
            else:
                try:
                    result = act(rec, pr, verdict, files)
                except Exception:  # noqa: BLE001 - the PR stays open; the owner can merge it
                    logger.warning("autonomous merge failed for %s", rec.decision_id, exc_info=True)
                    report.errors += 1
                    continue
                if result == "merged":
                    report.merged += 1
                else:
                    report.left_for_owner += 1
                save(rec)
                continue
        if verdict.outcome == "would_merge":
            report.would_merge += 1
        else:
            report.left_for_owner += 1
            if ask_owner is not None:
                try:
                    ask_owner(rec, pr, verdict)
                except Exception:  # noqa: BLE001 - the ledger row below still records it
                    logger.warning("merge ask failed for %s", rec.decision_id, exc_info=True)
        key = f"{pr.head_sha}:{verdict.outcome}:{','.join(g.name for g in verdict.failed)}"
        if rec.autonomy_checked_key == key:
            continue  # nothing changed since the last ledger entry
        record_activity(
            ledger_entry(
                tenant_id=tenant_id,
                project=rec.project,
                decision_id=rec.decision_id,
                pr_number=rec.pr_number,
                pr_url=rec.pr_url,
                head_sha=pr.head_sha,
                verdict=verdict,
                shadow=mode != "on",
            )
        )
        rec.autonomy_checked_key = key
        save(rec)
    return report


def _safe(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 — unreadable counts as a failed gate
        return None
