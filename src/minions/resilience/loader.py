"""Read-only picture loader (team-resilience Stage 1, R3).

Builds a :class:`ProjectPicture` from strict GitHub reads only: the default
head and its check runs, each protected branch's required checks (the
default branch's and each PR base's own), and the open PRs with the check
runs at each PR's own head. Every read keeps its outcome: a wrong shape, a
short page with more to fetch, a total count above what came back, a 403 or
an error is never an empty complete read.

A required check is matched by name *and* its app when branch protection
restricts it to one; a requirement with no app restriction could be met by
any app or a commit status, which this loader does not read, so that
policy is unknown. Check runs have no ordered attempts here, so two runs of
one check at one head are ambiguous.

Attempts and delivery-state facts have no loader yet, so they are
``not_configured``: the delivery state is unknown, which is the truth.
Check runs carry no structured failure evidence, so their failure identity
is unknown and cannot prove two failures are the same.

Reads only. No store writes, no GitHub writes, no LLM. The caller must
resolve the tenant's canonical project and repository before opening a
reader; the loader refuses a reader for any other repository.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from minions.resilience.identity import FailureEvidence, failure_id
from minions.resilience.picture import CheckFact, PrFact, ProjectPicture, ReadOutcome, Scope


class _Result(Protocol):
    items: list[dict[str, Any]]
    outcome: str


class _Reader(Protocol):
    repo: str

    def get_default_branch(self) -> str: ...
    def get_branch_ref(self, branch: str) -> Any: ...
    def read_branch_protection(self, branch: str) -> tuple[str, dict[str, Any] | None]: ...
    def read_open_pull_requests(self, *, per_page: int = 100) -> _Result: ...
    def read_check_runs(self, sha: str, *, per_page: int = 100) -> _Result: ...


_OUTCOMES = {
    "complete": ReadOutcome.COMPLETE,
    "truncated": ReadOutcome.TRUNCATED,
    "no_access": ReadOutcome.NO_ACCESS,
    "unreadable": ReadOutcome.UNREADABLE,
}


class _ForeignPr(Exception):  # noqa: N818 - internal control flow, never raised out
    """An open-PR read returned a PR based in another repository."""


def _outcome(exc: Exception) -> ReadOutcome:
    code = getattr(exc, "status_code", None)
    return ReadOutcome.NO_ACCESS if code in (401, 403, 404) else ReadOutcome.UNREADABLE


def _app(app_id: object) -> str:
    return f"app:{app_id}"


def _checks(reader: _Reader, sha: str) -> tuple[tuple[CheckFact, ...], ReadOutcome]:
    if not sha:
        return (), ReadOutcome.UNREADABLE
    try:
        res = reader.read_check_runs(sha)
    except Exception as exc:  # noqa: BLE001 - every failed read is recorded, never raised
        return (), _outcome(exc)
    read = _OUTCOMES.get(res.outcome, ReadOutcome.UNREADABLE)
    facts: list[CheckFact] = []
    for run in res.items:
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "") if status == "completed" else "pending"
        failure = None
        if conclusion == "failure":
            failure = failure_id(
                FailureEvidence(kind="none", source="ci", step=str(run.get("name") or ""))
            )
        app = str(run.get("app_id") or "")
        facts.append(
            CheckFact(
                sha=str(run.get("head_sha") or ""),
                workflow=_app(app) if app else "app:unknown",
                name=str(run.get("name") or ""),
                conclusion=conclusion or "unknown",
                failure=failure,
                run_id=str(run.get("id") or ""),
            )
        )
    return tuple(facts), read


def _required(reader: _Reader, branch: str) -> tuple[tuple[str, str], ...] | None:
    """The branch's required checks as (app, name), or None when the policy
    is not provably known (no access, unreadable, or a requirement any app
    or a commit status could meet)."""
    try:
        state, body = reader.read_branch_protection(branch)
    except Exception:  # noqa: BLE001
        return None
    if state == "unprotected":
        return ()
    if state != "protected" or body is None:
        return None
    rsc = body.get("required_status_checks")
    if rsc is None:
        return ()  # protected, but no status checks are required
    if not isinstance(rsc, dict):
        return None
    checks = rsc.get("checks")
    contexts = rsc.get("contexts", [])
    if contexts is None:
        contexts = []
    if not isinstance(contexts, list) or not all(
        isinstance(x, str) and x.strip() for x in contexts
    ):
        return None
    if checks is None:
        return None if contexts else ()
    if not isinstance(checks, list):
        return None  # a malformed value is unknown policy, never "none required"
    out: list[tuple[str, str]] = []
    for c in checks:
        if not isinstance(c, dict):
            return None
        name = c.get("context")
        app = c.get("app_id")
        if not isinstance(name, str) or not name.strip():
            return None
        if not isinstance(app, int) or isinstance(app, bool) or app <= 0:
            return None  # any app (-1/None) or a malformed id: not provably pinned
        out.append((_app(app), name))
    # every required context must be one of the app-pinned checks; an extra
    # context (a commit status or an unpinned check) makes the policy unknown
    if {str(x) for x in contexts} - {name for _, name in out}:
        return None
    return tuple(sorted(set(out)))


def load_picture(reader: _Reader, scope: Scope, now: datetime) -> ProjectPicture:
    """One read of the scope's repository; never raises on a failed GitHub
    read. Refuses, before any read, a reader for another repository."""
    if not scope.repo_id or reader.repo.lower() != scope.repo_id.lower():
        raise ValueError("the reader is not for the scope's repository")
    branch: str | None = None
    head: str | None = None
    head_checks: tuple[CheckFact, ...] = ()
    head_read = ReadOutcome.UNREADABLE
    required: tuple[tuple[str, str], ...] | None = None
    policies: dict[str, tuple[tuple[str, str], ...] | None] = {}
    try:
        branch = reader.get_default_branch()
        head = str(reader.get_branch_ref(branch).sha)
        head_checks, head_read = _checks(reader, head)
        required = policies[branch] = _required(reader, branch)
    except Exception as exc:  # noqa: BLE001
        head_read = _outcome(exc)
    prs: list[PrFact] = []
    try:
        res = reader.read_open_pull_requests()
        prs_read = _OUTCOMES.get(res.outcome, ReadOutcome.UNREADABLE)
        if any(str(pr.get("base_repo") or "").lower() != reader.repo.lower() for pr in res.items):
            # a PR whose base is another repository is not this scope's:
            # refuse the inventory before any fact or check read
            raise _ForeignPr
        for pr in res.items:
            base = str(pr.get("base_ref") or "")
            same_repo = str(pr.get("base_repo") or "").lower() == reader.repo.lower()
            if base and same_repo and base not in policies:
                policies[base] = _required(reader, base)
            sha = str(pr.get("head_sha") or "")
            checks, read = _checks(reader, sha)
            prs.append(
                PrFact(
                    number=int(pr["number"]),
                    repo_id=reader.repo,
                    head_sha=sha,
                    base_sha=str(pr.get("base_sha") or ""),
                    crew_authored=False,
                    files=(),
                    checks=checks,
                    files_read=ReadOutcome.NOT_CONFIGURED,
                    checks_read=read,
                    required_checks=policies.get(base) if base and same_repo else None,
                    base_ref=base,
                )
            )
    except _ForeignPr:
        prs, prs_read = [], ReadOutcome.UNREADABLE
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
