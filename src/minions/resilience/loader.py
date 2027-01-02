"""Read-only picture loader (team-resilience Stage 1, R3).

Builds a :class:`ProjectPicture` from GitHub reads only: the default head
and its check runs, the branch's required checks, and the open PRs with
the check runs at each PR's own head. Every read records how it went; a
failed or capped read is kept as such, never as empty.

Attempts and delivery-state facts have no loader yet, so they are
``not_configured``: the picture's delivery state is then unknown, which is
the truth. Check runs carry no structured failure evidence, so their
failure identity is unknown and cannot prove two failures are the same.

Reads only. No store writes, no GitHub writes, no LLM.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from minions.resilience.identity import FailureEvidence, failure_id
from minions.resilience.picture import CheckFact, PrFact, ProjectPicture, ReadOutcome, Scope

# GitHub check runs are keyed by name within a repository.
CHECKS = "checks"
PR_PAGE = 50
RUN_PAGE = 100


class _Reader(Protocol):
    repo: str

    def get_default_branch(self) -> str: ...
    def get_branch_ref(self, branch: str) -> Any: ...
    def get_branch_protection(self, branch: str) -> dict[str, Any] | None: ...
    def list_open_pull_requests(self, *, per_page: int = 50) -> list[dict[str, Any]]: ...
    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]: ...


def _outcome(exc: Exception) -> ReadOutcome:
    code = getattr(exc, "status_code", None)
    return ReadOutcome.NO_ACCESS if code in (401, 403, 404) else ReadOutcome.UNREADABLE


def _checks(reader: _Reader, sha: str) -> tuple[tuple[CheckFact, ...], ReadOutcome]:
    try:
        runs = reader.list_commit_check_runs(sha)
    except Exception as exc:  # noqa: BLE001 - every failed read is recorded, never raised
        return (), _outcome(exc)
    facts: list[CheckFact] = []
    for run in runs:
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "") if status == "completed" else "pending"
        failure = None
        if conclusion == "failure":
            failure = failure_id(
                FailureEvidence(kind="none", source="ci", step=str(run.get("name") or ""))
            )
        facts.append(
            CheckFact(
                sha=str(run.get("head_sha") or ""),
                workflow=CHECKS,
                name=str(run.get("name") or ""),
                conclusion=conclusion or "unknown",
                failure=failure,
                run_id=str(run.get("id") or ""),
            )
        )
    read = ReadOutcome.TRUNCATED if len(runs) >= RUN_PAGE else ReadOutcome.COMPLETE
    return tuple(facts), read


def _required(protection: dict[str, Any] | None) -> tuple[tuple[str, str], ...] | None:
    if protection is None:
        return None
    rsc = protection.get("required_status_checks") or {}
    names = {str(c.get("context") or "") for c in rsc.get("checks") or []}
    names |= {str(c) for c in rsc.get("contexts") or []}
    return tuple((CHECKS, n) for n in sorted(n for n in names if n))


def load_picture(reader: _Reader, scope: Scope, now: datetime) -> ProjectPicture:
    """One read of the repository; never raises on a failed GitHub read."""
    branch: str | None = None
    head: str | None = None
    head_checks: tuple[CheckFact, ...] = ()
    head_read = ReadOutcome.UNREADABLE
    required: tuple[tuple[str, str], ...] | None = None
    try:
        branch = reader.get_default_branch()
        head = str(reader.get_branch_ref(branch).sha)
        head_checks, head_read = _checks(reader, head)
        required = _required(reader.get_branch_protection(branch))
    except Exception as exc:  # noqa: BLE001
        head_read = _outcome(exc)
    prs: list[PrFact] = []
    prs_read = ReadOutcome.COMPLETE
    try:
        raw = reader.list_open_pull_requests(per_page=PR_PAGE)
        if len(raw) >= PR_PAGE:
            prs_read = ReadOutcome.TRUNCATED
        for pr in raw:
            sha = str(pr.get("head_sha") or "")
            checks, read = _checks(reader, sha) if sha else ((), ReadOutcome.UNREADABLE)
            if read is not ReadOutcome.COMPLETE and prs_read is ReadOutcome.COMPLETE:
                prs_read = ReadOutcome.PARTIAL
            prs.append(
                PrFact(
                    number=int(pr["number"]),
                    repo_id=reader.repo,
                    head_sha=sha,
                    base_sha="",
                    crew_authored=False,
                    files=(),
                    checks=checks,
                    files_read=ReadOutcome.NOT_CONFIGURED,
                )
            )
    except Exception as exc:  # noqa: BLE001
        prs, prs_read = [], _outcome(exc)
    return ProjectPicture(
        scope=scope,
        read_at=now,
        generation=f"gh:{now.isoformat()}",
        default_branch=branch,
        head_sha=head,
        head_checks=head_checks,
        head_checks_read=head_read,
        open_prs=tuple(prs),
        prs_read=prs_read,
        attempts=(),
        attempts_read=ReadOutcome.NOT_CONFIGURED,
        delivery_read=ReadOutcome.NOT_CONFIGURED,
        required_checks=required,
    )
