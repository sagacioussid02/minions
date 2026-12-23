"""Crash reconciliation for GitHub writes (One Source of Truth PR 4, D4).

The required test: kill the worker after GitHub has accepted a write but
before Minions records it. On recovery the system reconciles against
GitHub — no duplicate PR, no duplicate merge. Outcomes that cannot be
proved are held for a human, never retried blind.
"""

from __future__ import annotations

from typing import Any

import pytest

from minions.github.client import GitHubError
from minions.github.models import PullRequest
from minions.github.reconcile import (
    AmbiguousOutcomeError,
    adopt_existing_pull_request,
    adopted_merge,
    ensure_pull_request,
)

BRANCH = "minions/eng/fix-the-thing-1234abcd"


def _pr(
    number: int, *, state: str = "open", merged: bool = False, head: str = BRANCH
) -> PullRequest:
    return PullRequest(
        number=number,
        title="Fix the thing",
        body="body",
        state=state,
        head=head,
        head_sha="abc123",
        base="main",
        draft=True,
        html_url=f"https://github.com/x/y/pull/{number}",
        merged=merged,
    )


class FakeGitHub:
    """A GitHub stand-in whose server state survives 'worker death'.

    ``crash_after_accept`` models the D4 window precisely: the create is
    recorded server-side, then the response is lost (a transport error),
    so the caller never learns the PR exists.
    """

    def __init__(self) -> None:
        self.prs: dict[str, PullRequest] = {}
        self.created = 0
        self.crash_after_accept = False
        self.fail_lookup_status: int | None = None
        self.create_error: GitHubError | None = None

    def find_pull_request_for_branch(self, *, branch: str) -> PullRequest | None:
        if self.fail_lookup_status is not None:
            raise GitHubError("lookup failed", status_code=self.fail_lookup_status)
        return self.prs.get(branch)

    def open_pull_request(
        self, *, title: str, body: str, head: str, base: str, draft: bool
    ) -> PullRequest:
        if self.create_error is not None:
            raise self.create_error
        self.created += 1
        pr = _pr(100 + self.created, head=head)
        self.prs[head] = pr
        if self.crash_after_accept:
            raise GitHubError("connection reset by peer", status_code=None)
        return pr

    def get_pull_request(self, number: int) -> PullRequest:
        for pr in self.prs.values():
            if pr.number == number:
                return pr
        raise GitHubError("not found", status_code=404)


def _ensure(github: FakeGitHub) -> Any:
    return ensure_pull_request(
        github,  # type: ignore[arg-type]
        head=BRANCH,
        base="main",
        title="Fix the thing",
        body="body",
        draft=True,
        operation="engineer decision 1234abcd",
    )


def test_creates_when_nothing_exists() -> None:
    github = FakeGitHub()
    result = _ensure(github)
    assert result.adopted is False
    assert github.created == 1
    assert result.pr.number == 101


def test_adopts_an_existing_open_pr() -> None:
    github = FakeGitHub()
    github.prs[BRANCH] = _pr(7)
    result = _ensure(github)
    assert result.adopted is True
    assert result.pr.number == 7
    assert github.created == 0


def test_adopts_an_already_merged_pr() -> None:
    github = FakeGitHub()
    github.prs[BRANCH] = _pr(7, state="closed", merged=True)
    result = _ensure(github)
    assert result.adopted is True
    assert github.created == 0


def test_closed_unmerged_pr_is_held_for_a_human() -> None:
    github = FakeGitHub()
    github.prs[BRANCH] = _pr(7, state="closed", merged=False)
    with pytest.raises(AmbiguousOutcomeError) as held:
        _ensure(github)
    assert held.value.evidence["pr_number"] == 7
    assert github.created == 0


def test_unreadable_github_state_is_held_not_written_blind() -> None:
    github = FakeGitHub()
    github.fail_lookup_status = 503
    with pytest.raises(AmbiguousOutcomeError):
        _ensure(github)
    assert github.created == 0


def test_crash_after_accept_recovers_without_a_duplicate() -> None:
    """The D4 test: GitHub accepted the create; the worker died before
    recording it. Recovery adopts the landed PR — exactly one exists."""
    github = FakeGitHub()
    github.crash_after_accept = True

    first = _ensure(github)  # the dying attempt, reconciled inline
    assert first.adopted is True
    assert github.created == 1

    github.crash_after_accept = False
    second = _ensure(github)  # the recovery run
    assert second.adopted is True
    assert second.pr.number == first.pr.number
    assert github.created == 1  # still exactly one PR


def test_ambiguous_create_with_nothing_landed_is_held() -> None:
    github = FakeGitHub()
    github.create_error = GitHubError("502 bad gateway", status_code=502)
    with pytest.raises(AmbiguousOutcomeError) as held:
        _ensure(github)
    assert held.value.evidence["head"] == BRANCH
    assert github.created == 0


def test_definitive_refusal_propagates() -> None:
    github = FakeGitHub()
    github.create_error = GitHubError("403 forbidden", status_code=403)
    with pytest.raises(GitHubError):
        _ensure(github)


def test_adopt_existing_is_lookup_only() -> None:
    github = FakeGitHub()
    assert adopt_existing_pull_request(github, head=BRANCH, operation="op") is None  # type: ignore[arg-type]
    github.prs[BRANCH] = _pr(9)
    found = adopt_existing_pull_request(github, head=BRANCH, operation="op")  # type: ignore[arg-type]
    assert found is not None and found.pr.number == 9 and found.adopted is True
    assert github.created == 0


# ---- merge-state adoption (read side) --------------------------------------------


def test_adopted_merge_reads_githubs_fact() -> None:
    github = FakeGitHub()
    github.prs[BRANCH] = _pr(7, state="closed", merged=True)
    assert adopted_merge(github, number=7) is True
    github.prs[BRANCH] = _pr(7, state="open", merged=False)
    assert adopted_merge(github, number=7) is False


def test_adopted_merge_unreadable_state_proves_nothing() -> None:
    assert adopted_merge(object(), number=7) is False  # no such method at all

    class Down:
        def get_pull_request(self, number: int) -> PullRequest:
            raise GitHubError("503", status_code=503)

    assert adopted_merge(Down(), number=7) is False
