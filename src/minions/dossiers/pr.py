"""The dossier PR: open it, then ask (openspec dossier-at-onboarding D5).

A verified dossier opens one pull request at once, on the ``minions/dossier``
branch, touching only the dossier file and ready for review. Then the owner
is asked, with a ``DOSSIER_MERGE`` decision that pins the PR's head. The
merge itself happens in the PR review-loop sweep
(``scheduled.pr_review_loop.sweep_dossier_prs``), only after approval, only
on that head, and only when the PR changes nothing but the dossier file.

One open dossier PR per project: a refresh writes the new dossier onto the
same branch, and the earlier ask is withdrawn for a new one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from minions.approval.service import NotificationError, submit_for_approval
from minions.dossiers.refresh import DRAFT_ID_KEY, TARGET_PATH_KEY, target_path_for
from minions.github.client import GitHubError
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.dossier import DossierDraft
from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

BRANCH = "minions/dossier"
PR_NUMBER_KEY = "dossier_pr_number"
HEAD_SHA_KEY = "dossier_head_sha"
CLOSED_KEY = "dossier_pr_closed_at"
BLOCKED_KEY = "dossier_merge_blocked"
RECONCILE_KEY = "dossier_merge_reconcile"
ATTEMPT_KEY = "dossier_merge_attempt"
SUPERSEDED = "superseded: a newer dossier or a new push is on the PR"


class DossierGitHub(Protocol):
    def find_pull_request_for_branch(self, *, branch: str) -> Any: ...
    def get_branch_ref(self, branch: str) -> Any: ...
    def delete_branch(self, *, name: str) -> None: ...
    def create_branch(self, *, name: str, base_sha: str) -> Any: ...
    def get_file_sha(self, *, path: str, branch: str) -> str | None: ...
    def update_file(
        self, *, branch: str, path: str, content: bytes | str, message: str, sha: str | None = None
    ) -> str: ...
    def open_pull_request(
        self, *, title: str, body: str, head: str, base: str = "main", draft: bool = True
    ) -> Any: ...


class DecisionStoreLike(Protocol):
    def save(self, decision: Decision) -> Any: ...
    def list_all(self) -> list[Decision]: ...
    def update_status(
        self, decision_id: Any, status: DecisionStatus, *, reason: str | None = ...
    ) -> Any: ...


@dataclass(frozen=True)
class OpenedPR:
    number: int
    head_sha: str
    url: str
    reused: bool


def _pr_body(draft: DossierDraft) -> str:
    sections = ", ".join(s.value for s in draft.sections_present) or "(none)"
    return "\n".join(
        [
            "The crew's write-up of this project: what it is for, how it is built and",
            "shipped, and where the risk is. Every claim cites the repo and was checked",
            f"against `{draft.commit_sha[:12]}` before this PR opened.",
            "",
            f"- Sections: {sections}",
            f"- Crew: `{draft.crew_version}`",
            "",
            "Minions merges this only after the owner approves it, only if nobody has",
            "pushed to it since, and only if it changes nothing but the dossier file.",
        ]
    )


def open_dossier_pr(draft: DossierDraft, manifest: Manifest, gh: DossierGitHub) -> OpenedPR:
    """Write the dossier onto ``minions/dossier`` and open its PR, or update
    the one already open (D5: one open dossier PR per project)."""
    path = target_path_for(manifest)
    base = manifest.source.default_branch or "main"
    existing = gh.find_pull_request_for_branch(branch=BRANCH)
    open_pr = existing if existing is not None and existing.state == "open" else None
    if open_pr is None:
        # A merged or closed dossier PR leaves its branch behind: start afresh.
        try:
            gh.get_branch_ref(BRANCH)
            gh.delete_branch(name=BRANCH)
        except GitHubError as e:
            if e.status_code != 404:
                raise
        gh.create_branch(name=BRANCH, base_sha=gh.get_branch_ref(base).sha)
    head = gh.update_file(
        branch=BRANCH,
        path=path,
        content=draft.markdown,
        message=f"dossier: {path} at {draft.commit_sha[:8]}",
        sha=gh.get_file_sha(path=path, branch=BRANCH),
    )
    if open_pr is not None:
        return OpenedPR(open_pr.number, head, open_pr.html_url, reused=True)
    pr = gh.open_pull_request(
        title=f"Project dossier for {manifest.name}",
        body=_pr_body(draft),
        head=BRANCH,
        base=base,
        draft=False,
    )
    return OpenedPR(pr.number, head, pr.html_url, reused=False)


def _extra(decision: Decision) -> dict[str, Any]:
    return dict(getattr(decision, "model_extra", None) or {})


def is_dossier_merge(decision: Decision) -> bool:
    return decision.type == DecisionType.DOSSIER_MERGE


def pinned(decision: Decision) -> tuple[int | None, str | None, str | None]:
    """(pr_number, head_sha, path) the owner is asked about."""
    extra = _extra(decision)
    number = extra.get(PR_NUMBER_KEY)
    return (
        int(number) if number is not None else None,
        extra.get(HEAD_SHA_KEY),
        extra.get(TARGET_PATH_KEY),
    )


def withdraw_open_asks(project: str, store: DecisionStoreLike, *, reason: str = SUPERSEDED) -> int:
    """Withdraw the project's pending or approved dossier asks (D5: superseded)."""
    n = 0
    for d in store.list_all():
        if (
            d.project == project
            and is_dossier_merge(d)
            and d.status in (DecisionStatus.PENDING, DecisionStatus.APPROVED)
        ):
            store.update_status(d.id, DecisionStatus.TIMED_OUT, reason=reason)
            n += 1
    return n


def ask_to_merge(
    *,
    project: str,
    tenant_id: str | None,
    draft_id: str,
    path: str,
    pr_number: int,
    pr_url: str,
    head_sha: str,
    store: DecisionStoreLike,
    notifier: Any,
    sections: str = "",
    verifier_log: str = "",
) -> Decision:
    """File the ``DOSSIER_MERGE`` decision for this PR head, withdrawing any
    earlier ask for the project. A failed notification is logged: the ask is
    saved and HQ shows it either way."""
    withdraw_open_asks(project, store)
    decision = Decision(
        project=project,
        type=DecisionType.DOSSIER_MERGE,
        risk="low",
        summary=f"Merge the project dossier into {project}",
        rationale=(
            "The crew read the repo and wrote up what the project is for and how it is "
            "built, and opened a pull request with the dossier at the head below. "
            "Approving records your answer; the crew merges it on its next pass, only "
            "if the head has not moved. Declining closes it, and the crew still uses "
            "the dossier."
        ),
        diff_or_plan="\n".join(
            [
                f"- Pull request: {pr_url}",
                f"- Head: `{head_sha[:12]}`",
                f"- File: `{path}`",
                f"- Sections: {sections or '(none)'}",
                "",
                "### Verifier",
                "```",
                (verifier_log or "(no log recorded)").strip()[:2000],
                "```",
            ]
        ),
        proposer_role="cloud_devops",
        proposer_agent_id=f"discoverer@{project}",
        requested_by_role="discoverer",
        pr_url=pr_url,
        tenant_id=tenant_id,
    )
    decision.__pydantic_extra__ = {
        DRAFT_ID_KEY: draft_id,
        TARGET_PATH_KEY: path,
        PR_NUMBER_KEY: pr_number,
        HEAD_SHA_KEY: head_sha,
    }
    try:
        submit_for_approval(decision, store=store, notifier=notifier)  # type: ignore[arg-type]
    except NotificationError:
        logger.warning("the owner was not told about dossier ask %s", decision.id)
    return decision


def open_and_ask(
    draft: DossierDraft,
    manifest: Manifest,
    *,
    gh: DossierGitHub,
    store: DecisionStoreLike,
    notifier: Any,
) -> tuple[DossierDraft, Decision]:
    """D5 steps 1 and 2: the PR, then the ask. Returns the draft marked
    ``pr_open`` (the caller saves it) and the decision."""
    from minions.models.dossier import DossierStatus

    opened = open_dossier_pr(draft, manifest, gh)
    updated = draft.model_copy(
        update={
            "status": DossierStatus.PR_OPEN,
            "pr_number": opened.number,
            "pr_url": opened.url,
        }
    )
    decision = ask_to_merge(
        project=manifest.name,
        tenant_id=manifest.tenant_id,
        draft_id=str(draft.id),
        path=target_path_for(manifest),
        pr_number=opened.number,
        pr_url=opened.url,
        head_sha=opened.head_sha,
        store=store,
        notifier=notifier,
        sections=", ".join(s.value for s in draft.sections_present),
        verifier_log=draft.verifier_log or "",
    )
    return updated, decision
