"""The dossier PR: open, then ask, then merge only on approval (dossier-at-onboarding D5; task 4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions.approval.store import DecisionStore
from minions.dossiers.analysis import AnalysisDeps, run_dossier_analysis
from minions.dossiers.pr import (
    ATTEMPT_KEY,
    BLOCKED_KEY,
    BRANCH,
    CLOSED_KEY,
    HEAD_SHA_KEY,
    RECONCILE_KEY,
    open_and_ask,
)
from minions.dossiers.store import DossierDraftStore
from minions.github.client import GitHubError
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.dossier import DossierDraft, DossierStatus
from minions.models.manifest import Manifest
from minions.scheduled.pr_review_loop import sweep_dossier_prs
from minions.scheduled.scheduler import (
    ProjectInput,
    SchedulerInputs,
    TenantInput,
    materialize_jobs,
)

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
PATH = "PROJECT_DOSSIER.md"


@dataclass
class PR:
    number: int
    head_sha: str
    html_url: str
    state: str = "open"
    merged: bool = False
    draft: bool = False


@dataclass
class FakeGitHub:
    """Just enough of the GitHub client for the dossier flow."""

    branches: dict[str, str] = field(default_factory=lambda: {"main": "base0"})
    files: dict[tuple[str, str], str] = field(default_factory=dict)
    prs: list[PR] = field(default_factory=list)
    pr_files: dict[int, list[str]] = field(default_factory=dict)
    merged: list[tuple[int, str | None]] = field(default_factory=list)
    comments: list[tuple[int, str]] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    refuse_merge: bool = False
    commits: int = 0

    def find_pull_request_for_branch(self, *, branch: str) -> PR | None:
        return self.prs[-1] if self.prs else None

    def get_branch_ref(self, branch: str) -> Any:
        if branch not in self.branches:
            raise GitHubError("not found", status_code=404)
        return type("Ref", (), {"name": branch, "sha": self.branches[branch]})()

    def delete_branch(self, *, name: str) -> None:
        self.deleted.append(name)
        self.branches.pop(name, None)

    def create_branch(self, *, name: str, base_sha: str) -> Any:
        self.branches[name] = base_sha
        return None

    def get_file_sha(self, *, path: str, branch: str) -> str | None:
        return "blob" if (branch, path) in self.files else None

    def update_file(
        self, *, branch: str, path: str, content: Any, message: str, sha: Any = None
    ) -> str:
        self.commits += 1
        self.files[(branch, path)] = str(content)
        head = f"head{self.commits}"
        self.branches[branch] = head
        for pr in self.prs:
            if pr.state == "open":
                pr.head_sha = head
        return head

    def open_pull_request(
        self, *, title: str, body: str, head: str, base: str = "main", draft: bool = True
    ) -> PR:
        pr = PR(
            len(self.prs) + 7,
            self.branches[head],
            f"https://github.test/pr/{len(self.prs) + 7}",
            draft=draft,
        )
        self.prs.append(pr)
        self.pr_files[pr.number] = [PATH]
        return pr

    def get_pull_request(self, number: int) -> PR:
        return next(p for p in self.prs if p.number == number)

    def list_pull_request_files(self, number: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return [{"filename": f} for f in self.pr_files[number]]

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        if self.refuse_merge:
            raise GitHubError("Required status check is expected", status_code=405)
        self.merged.append((number, sha))
        self.get_pull_request(number).merged = True
        self.get_pull_request(number).state = "closed"
        return True

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append((number, body))

    def close_pull_request(self, *, number: int) -> PR:
        pr = self.get_pull_request(number)
        pr.state = "closed"
        return pr


class Notifier:
    def __init__(self) -> None:
        self.asked: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.asked.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass


def _manifest(publish: bool = True) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "demo",
            "description": "d",
            "source": {"kind": "github", "repo": "acme/demo", "default_branch": "main"},
            "weekly_budget_usd": 5,
            "monthly_budget_usd": 20,
            "owner": "owner@example.test",
            "tenant_id": TENANT,
            "dossier": {"publish": publish},
        }
    )


def _draft(sha: str = "c0ffee00") -> DossierDraft:
    return DossierDraft(project="demo", commit_sha=sha, markdown=f"# Purpose\nat {sha}\n")


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.gh = FakeGitHub()
        self.decisions = DecisionStore(tmp_path / "decisions.json")
        self.dossiers = DossierDraftStore(tmp_path / "dossiers.json")
        self.notifier = Notifier()

    def open(self, draft: DossierDraft | None = None) -> tuple[DossierDraft, Decision]:
        draft = draft or _draft()
        self.dossiers.save(draft)
        updated, decision = open_and_ask(
            draft, _manifest(), gh=self.gh, store=self.decisions, notifier=self.notifier
        )
        self.dossiers.save(updated)
        return updated, decision

    def sweep(self, *, frozen: bool = False) -> list[Any]:
        return sweep_dossier_prs(
            self.decisions.list_all(),
            open_github=lambda _p: self.gh,
            decision_store=self.decisions,
            dossier_store=self.dossiers,
            notifier=self.notifier,
            frozen=lambda _p: frozen,
            now=NOW,
        )

    def decide(self, decision: Decision, status: DecisionStatus) -> None:
        self.decisions.update_status(decision.id, status)

    def status(self, decision: Decision) -> DecisionStatus:
        got = self.decisions.get(decision.id)
        assert got is not None
        return got.status

    def draft_status(self, draft: DossierDraft) -> DossierStatus:
        got = self.dossiers.get(str(draft.id))
        assert got is not None
        return got.status


# ---- open, then ask ----------------------------------------------------------


def test_a_verified_dossier_opens_one_ready_pr_then_asks(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    (pr,) = w.gh.prs
    assert pr.draft is False
    assert w.gh.files[(BRANCH, PATH)].startswith("# Purpose")
    assert w.gh.branches[BRANCH] == pr.head_sha
    assert draft.status == DossierStatus.PR_OPEN and draft.pr_number == pr.number
    assert decision.type == DecisionType.DOSSIER_MERGE and decision.risk == "low"
    assert decision.status == DecisionStatus.PENDING
    assert (decision.model_extra or {})[HEAD_SHA_KEY] == pr.head_sha
    assert w.notifier.asked == [decision]


def test_only_one_dossier_pr_a_refresh_updates_it_and_asks_again(tmp_path: Path) -> None:
    w = World(tmp_path)
    _, first = w.open()
    _, second = w.open(_draft("feedface"))
    assert len(w.gh.prs) == 1
    assert w.status(first) == DecisionStatus.TIMED_OUT
    assert w.status(second) == DecisionStatus.PENDING
    assert (second.model_extra or {})[HEAD_SHA_KEY] == w.gh.prs[0].head_sha


def test_a_closed_dossier_pr_leaves_a_branch_that_starts_afresh(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.open()
    w.gh.prs[0].state = "closed"
    w.open(_draft("feedface"))
    assert w.gh.deleted == [BRANCH]
    assert len(w.gh.prs) == 2


# ---- the sweep ---------------------------------------------------------------


def test_owner_approves_and_the_unchanged_pr_merges_on_its_head(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    (out,) = w.sweep()
    assert out.action == "merged"
    assert w.gh.merged == [(w.gh.prs[0].number, w.gh.prs[0].head_sha)]
    assert w.status(decision) == DecisionStatus.EXECUTED
    assert w.draft_status(draft) == DossierStatus.MERGED


def test_nothing_merges_while_the_owner_has_not_answered(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.open()
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert w.gh.merged == []


# ---- the sweep stamps the observation HQ confirms from (#534) ----------------


def _sweep_at(w: World, when: datetime, **overrides: Any) -> list[Any]:
    kwargs: dict[str, Any] = {
        "open_github": lambda _p: w.gh,
        "decision_store": w.decisions,
        "dossier_store": w.dossiers,
        "notifier": w.notifier,
        "frozen": lambda _p: False,
        "now": when,
    }
    kwargs.update(overrides)
    return sweep_dossier_prs(w.decisions.list_all(), **kwargs)


def _observed(w: World, draft: DossierDraft) -> DossierDraft:
    got = w.dossiers.get(str(draft.id))
    assert got is not None
    return got


def test_a_pending_sweep_stamps_the_open_observation(tmp_path: Path) -> None:
    """Regression (#534): the sweep read the PR every pass but never wrote
    the observation, so the dossier stayed unconfirmed forever while the
    decision detail claimed it open. A verified unchanged-open read must
    stamp gh_pr_state/last_synced_at on the draft."""
    w = World(tmp_path)
    draft, _ = w.open()
    assert _observed(w, draft).gh_pr_state is None
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert "confirms" in (out.reason or "")
    got = _observed(w, draft)
    assert got.gh_pr_state == "open"
    assert got.last_synced_at == NOW
    # Evidence only: the local lifecycle is untouched.
    assert got.status is DossierStatus.PR_OPEN


def test_repeated_sweeps_refresh_the_observation_timestamp(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, _ = w.open()
    w.sweep()
    later = NOW + timedelta(hours=2)
    _sweep_at(w, later)
    assert _observed(w, draft).last_synced_at == later
    # An older observation never overwrites a newer one.
    _sweep_at(w, NOW)
    assert _observed(w, draft).last_synced_at == later


def test_no_github_access_stamps_nothing_and_says_so(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, _ = w.open()
    (out,) = _sweep_at(w, NOW, open_github=lambda _p: None)
    assert out.action == "waiting" and out.reason == "no GitHub access"
    got = _observed(w, draft)
    assert got.gh_pr_state is None and got.last_synced_at is None


def test_a_404_read_stamps_nothing_and_the_ask_survives(tmp_path: Path) -> None:
    """An ambiguous 404 is not proof the PR is gone: no stamp, no terminal
    state, the pending ask stands (#534, Dot's fixture)."""

    class NotFound(FakeGitHub):
        def get_pull_request(self, number: int) -> PR:
            raise GitHubError("Not Found", status_code=404)

    w = World(tmp_path)
    draft, decision = w.open()
    w.gh = NotFound()
    (out,) = w.sweep()
    assert out.action == "blocked" and "GitHubError" in (out.reason or "")
    got = _observed(w, draft)
    assert got.gh_pr_state is None and got.last_synced_at is None
    assert w.status(decision) == DecisionStatus.PENDING


def test_a_response_for_a_different_pr_stamps_nothing(tmp_path: Path) -> None:
    """A read that comes back naming another repo's PR (same number and
    head, different URL) is not evidence for this dossier: fail closed,
    no stamp, and the outcome must not claim confirmation."""

    class WrongRepo(FakeGitHub):
        def get_pull_request(self, number: int) -> PR:
            real = next(p for p in self.prs if p.number == number)
            return PR(number, real.head_sha, "https://github.test/other-repo/pull/7")

    w = World(tmp_path)
    draft, _ = w.open()
    w.gh = WrongRepo(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "waiting" and "confirms" not in (out.reason or "")
    got = _observed(w, draft)
    assert got.gh_pr_state is None and got.last_synced_at is None


def test_a_settled_draft_is_never_stamped_open(tmp_path: Path) -> None:
    """The CAS binds to the live lifecycle: once the draft has settled
    (here: kept after a decline), a late sweep read cannot stamp it open
    or overwrite newer evidence."""
    w = World(tmp_path)
    draft, _ = w.open()
    settled = _observed(w, draft).model_copy(update={"status": DossierStatus.KEPT})
    w.dossiers.save(settled)
    (out,) = w.sweep()
    assert out.action == "waiting"
    got = _observed(w, draft)
    assert got.gh_pr_state is None and got.last_synced_at is None
    assert got.status is DossierStatus.KEPT


# ---- terminal reconciliation + identity binding first (#534 r2) --------------


def test_a_manual_merge_reconciles_the_terminal_observation(tmp_path: Path) -> None:
    """Regression (#534 r2): the open stamp went indefinitely false after
    a hand merge — the draft settled locally as MERGED while its GitHub
    evidence still said open at the old time. The sweep's verified
    terminal read must reconcile gh_pr_state/last_synced_at too."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.sweep()
    assert _observed(w, draft).gh_pr_state == "open"
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    later = NOW + timedelta(minutes=15)
    (out,) = _sweep_at(w, later)
    assert out.action == "gone"
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED
    assert got.gh_pr_state == "merged"
    assert got.last_synced_at == later
    assert w.status(decision) == DecisionStatus.TIMED_OUT


def test_a_manual_close_reconciles_without_a_false_owner_decline(tmp_path: Path) -> None:
    """An external close is GitHub evidence, not an owner decline: the
    terminal observation lands, but the draft is never marked KEPT."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.sweep()
    w.gh.prs[0].state = "closed"
    later = NOW + timedelta(minutes=15)
    (out,) = _sweep_at(w, later)
    assert out.action == "gone"
    got = _observed(w, draft)
    assert got.gh_pr_state == "closed"
    assert got.last_synced_at == later
    assert got.status is DossierStatus.PR_OPEN
    assert w.status(decision) == DecisionStatus.TIMED_OUT


def test_repeated_observations_move_open_then_terminal_in_order(tmp_path: Path) -> None:
    """Same PR, several observations: each fresher read supersedes the
    last, and the terminal read ends the sequence."""
    w = World(tmp_path)
    draft, _ = w.open()
    w.sweep()
    _sweep_at(w, NOW + timedelta(hours=1))
    got = _observed(w, draft)
    assert got.gh_pr_state == "open" and got.last_synced_at == NOW + timedelta(hours=1)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    _sweep_at(w, NOW + timedelta(hours=2))
    got = _observed(w, draft)
    assert got.gh_pr_state == "merged" and got.last_synced_at == NOW + timedelta(hours=2)


def test_a_stale_open_read_never_overwrites_a_terminal_observation(tmp_path: Path) -> None:
    """Another observer already recorded the close at a later time than
    this sweep's read: the stale open read stamps nothing and the outcome
    must not claim confirmation."""
    w = World(tmp_path)
    draft, decision = w.open()
    closed_at = NOW + timedelta(minutes=15)
    assert w.dossiers.record_terminal_observation(
        _observed(w, draft).model_copy(
            update={"gh_pr_state": "closed", "last_synced_at": closed_at}
        )
    )
    (out,) = w.sweep()
    assert out.action == "waiting" and "confirms" not in (out.reason or "")
    got = _observed(w, draft)
    assert got.gh_pr_state == "closed" and got.last_synced_at == closed_at
    assert w.status(decision) == DecisionStatus.PENDING


class _WrongRepoMerged(FakeGitHub):
    """A read that comes back naming another repo's PR — same number,
    already merged there."""

    def get_pull_request(self, number: int) -> PR:
        real = next(p for p in self.prs if p.number == number)
        return PR(
            number,
            real.head_sha,
            "https://github.test/other-repo/pull/7",
            state="closed",
            merged=True,
        )


def test_a_wrong_repo_merged_response_settles_nothing(tmp_path: Path) -> None:
    """Regression (#534 r2): the identity check used to live inside the
    open stamp, after the terminal branch — a wrong-repo merged response
    marked the genuine draft MERGED and timed the pending ask out. Bound
    first, it settles nothing at all."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh = _WrongRepoMerged(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.PENDING
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state is None and got.last_synced_at is None


def test_a_response_matching_the_draft_but_not_the_ask_stamps_nothing(tmp_path: Path) -> None:
    """The response and the draft agree, but the ask names a different
    URL: the response is not evidence for this ask."""
    w = World(tmp_path)
    draft, decision = w.open()
    stored = w.decisions.get(decision.id)
    assert stored is not None
    stored.pr_url = "https://github.test/pr/999"
    w.decisions.save(stored)
    (out,) = w.sweep()
    assert out.action == "waiting" and "confirms" not in (out.reason or "")
    got = _observed(w, draft)
    assert got.gh_pr_state is None and got.last_synced_at is None
    assert w.status(decision) == DecisionStatus.PENDING


def test_an_approved_ask_never_merges_on_a_mismatched_response(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh = _WrongRepoMerged(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "blocked"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.APPROVED
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state is None


def test_a_crew_merge_stamps_the_terminal_observation(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    (out,) = w.sweep()
    assert out.action == "merged"
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED
    assert got.gh_pr_state == "merged" and got.last_synced_at == NOW


def test_a_decline_stamps_the_terminal_observation(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.REJECTED)
    (out,) = w.sweep()
    assert out.action == "closed"
    got = _observed(w, draft)
    assert got.status is DossierStatus.KEPT
    assert got.gh_pr_state == "closed" and got.last_synced_at == NOW


# ---- identity at every read + the terminal settle gate (#534 r3) ------------


class _WrongRepoOpen(FakeGitHub):
    """A read that comes back naming another repo's PR — same number,
    still open there."""

    def get_pull_request(self, number: int) -> PR:
        real = next(p for p in self.prs if p.number == number)
        return PR(number, real.head_sha, "https://github.test/other-repo/pull/7")


def test_a_decline_never_acts_on_a_wrong_repo_response(tmp_path: Path) -> None:
    """Regression (#534 r3): the declined path bypassed the identity check
    entirely — a same-number wrong-repo open response was commented on,
    closed, and written up as the owner's decline (the draft KEPT). Bound
    first, it does nothing at all, and a later pass with the right read
    performs the decline."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.REJECTED)
    good = w.gh
    w.gh = _WrongRepoOpen(prs=good.prs, pr_files=good.pr_files)
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert w.gh.comments == [] and good.prs[0].state == "open"
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state is None and got.last_synced_at is None
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(CLOSED_KEY)
    # Retryable: the next pass reads the real PR and performs the decline.
    w.gh = good
    (out,) = w.sweep()
    assert out.action == "closed"
    assert w.draft_status(draft) == DossierStatus.KEPT


class _SecondReadWrongRepoMerged(FakeGitHub):
    """The sweep's own read is the genuine PR; every later read (the merge
    path re-reads) names another repo's already-merged PR."""

    reads = 0

    def get_pull_request(self, number: int) -> PR:
        self.reads += 1
        real = next(p for p in self.prs if p.number == number)
        if self.reads == 1:
            return real
        return PR(
            number,
            real.head_sha,
            "https://github.test/other-repo/pull/7",
            state="closed",
            merged=True,
        )


def test_an_approved_ask_never_merges_on_the_merge_paths_own_reread(tmp_path: Path) -> None:
    """Regression (#534 r3): the sweep checked its first read, then
    merge_dossier_pr re-read unchecked — a wrong-repo merged response
    marked the genuine draft MERGED and the decision EXECUTED."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh = _SecondReadWrongRepoMerged(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "blocked"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.APPROVED
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state is None


class _SecondReadWrongRepoOpen(FakeGitHub):
    """First read genuine (the head moved); the re-ask's re-read names
    another repo's PR at a new head."""

    reads = 0

    def get_pull_request(self, number: int) -> PR:
        self.reads += 1
        real = next(p for p in self.prs if p.number == number)
        if self.reads == 1:
            return real
        return PR(number, "someone-elses-commit", "https://github.test/other-repo/pull/7")


def test_a_reask_is_never_filed_from_a_wrong_repo_reread(tmp_path: Path) -> None:
    """Regression (#534 r3): reask_dossier re-read unchecked and filed the
    new ask from that response's URL and head, withdrawing the real ask."""
    w = World(tmp_path)
    _, decision = w.open()
    w.gh.prs[0].head_sha = "someone-elses-commit"
    w.gh = _SecondReadWrongRepoOpen(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.PENDING
    assert len(w.decisions.list_all()) == 1


class _TerminalRefusingStore:
    """Delegates everything to the real store except the terminal CAS,
    which always refuses — the forced-persistence-failure probe."""

    def __init__(self, inner: DossierDraftStore) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        return False


def test_a_terminal_read_whose_stamp_is_refused_never_settles_the_ask(
    tmp_path: Path,
) -> None:
    """Regression (#534 r3): the terminal stamp's result was ignored —
    with the CAS forced to refuse, the ask still timed out and the draft
    settled locally, stranding the false "open" evidence forever. The ask
    now stays pending and retryable until the evidence lands."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    refusing = _TerminalRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.PENDING
    assert _observed(w, draft).status is DossierStatus.PR_OPEN
    # Retryable: with a working store the next pass reconciles and settles.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    assert _observed(w, draft).gh_pr_state == "merged"


def test_an_older_close_never_settles_over_a_newer_open_observation(
    tmp_path: Path,
) -> None:
    """Dot's fixture (#534 r3): open evidence at 12:15; a pass reads the
    PR closed but stamps at 12:00 — the terminal CAS refuses to move the
    evidence backwards, and the ask must not settle on it. A subsequent
    pass at a current time reconciles and settles."""
    w = World(tmp_path)
    draft, decision = w.open()
    _sweep_at(w, NOW + timedelta(minutes=15))
    got = _observed(w, draft)
    assert got.gh_pr_state == "open" and got.last_synced_at == NOW + timedelta(minutes=15)
    w.gh.prs[0].state = "closed"
    (out,) = _sweep_at(w, NOW)
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.PENDING
    got = _observed(w, draft)
    assert got.gh_pr_state == "open" and got.last_synced_at == NOW + timedelta(minutes=15)
    (out,) = _sweep_at(w, NOW + timedelta(minutes=30))
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    got = _observed(w, draft)
    assert got.gh_pr_state == "closed" and got.last_synced_at == NOW + timedelta(minutes=30)


def test_an_approved_ask_whose_terminal_stamp_is_refused_stays_approved(
    tmp_path: Path,
) -> None:
    """The approved path settles through merge_dossier_pr's own re-read;
    the same evidence gate applies there (#534 r3)."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    refusing = _TerminalRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.APPROVED
    assert _observed(w, draft).status is DossierStatus.PR_OPEN
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.EXECUTED


# ---- the terminal CAS is never bypassed (#534 r4) ---------------------------


class _ReceiptDuringMerge(FakeGitHub):
    """While the crew's merge call is in flight, another observer records
    a verified merged receipt a minute later than the merge itself."""

    dossiers: DossierDraftStore | None = None
    draft_id: str = ""

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        if self.dossiers is not None:
            current = self.dossiers.get(self.draft_id)
            assert current is not None
            self.dossiers.save(
                current.model_copy(
                    update={
                        "gh_pr_state": "merged",
                        "last_synced_at": NOW + timedelta(minutes=1),
                    }
                )
            )
        return super().merge_pull_request(number=number, commit_title=commit_title, sha=sha)


def test_a_crew_merge_never_regresses_a_newer_terminal_receipt(tmp_path: Path) -> None:
    """Regression (#534 r4): the post-merge lifecycle save wrote the
    terminal evidence unconditionally, regressing a newer verified
    receipt (12:01) to the merge time (12:00). The merge effect settles
    on the ask; the draft's evidence moves only through the CAS."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    gh = _ReceiptDuringMerge(prs=w.gh.prs, pr_files=w.gh.pr_files)
    gh.dossiers, gh.draft_id = w.dossiers, str(draft.id)
    w.gh = gh
    (out,) = w.sweep()
    assert out.action == "merged"
    assert w.status(decision) == DecisionStatus.EXECUTED
    got = _observed(w, draft)
    assert got.gh_pr_state == "merged"
    assert got.last_synced_at == NOW + timedelta(minutes=1)


class _ReassignDuringMerge(FakeGitHub):
    """While the crew's merge call is in flight, the decision's linked
    draft is reassigned to a different PR (#8)."""

    dossiers: DossierDraftStore | None = None
    draft_id: str = ""

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        if self.dossiers is not None:
            current = self.dossiers.get(self.draft_id)
            assert current is not None
            self.dossiers.save(
                current.model_copy(update={"pr_number": 8, "pr_url": "https://github.test/pr/8"})
            )
        return super().merge_pull_request(number=number, commit_title=commit_title, sha=sha)


def test_a_crew_merge_leaves_a_reassigned_draft_untouched(tmp_path: Path) -> None:
    """Regression (#534 r4): when the CAS refused (the linked draft now
    names PR #8), the post-merge fallback still marked that draft MERGED
    on PR #7's evidence. The #7 merge settles on the ask alone; the
    reassigned draft is not this merge's to touch."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    gh = _ReassignDuringMerge(prs=w.gh.prs, pr_files=w.gh.pr_files)
    gh.dossiers, gh.draft_id = w.dossiers, str(draft.id)
    w.gh = gh
    (out,) = w.sweep()
    assert out.action == "merged"
    assert w.gh.merged and w.status(decision) == DecisionStatus.EXECUTED
    got = _observed(w, draft)
    assert got.pr_number == 8
    assert got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state is None and got.last_synced_at is None


def test_a_bare_closed_state_with_no_stamp_never_settles_a_pending_ask(
    tmp_path: Path,
) -> None:
    """Regression (#534 r4): the recorded-receipt leg accepted a bare
    gh_pr_state="closed" with a NULL stamp as a durable receipt, settling
    a pending ask on a claim with no observation behind it. A receipt
    must carry its stamp; with the stamp leg forced to refuse, the ask
    stands until a real observation lands."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.dossiers.save(
        _observed(w, draft).model_copy(update={"gh_pr_state": "closed", "last_synced_at": None})
    )
    w.gh.prs[0].state = "closed"
    refusing = _TerminalRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "waiting"
    assert w.status(decision) == DecisionStatus.PENDING
    # Retryable: with a working store the terminal observation lands and
    # the ask settles on the receipt.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    got = _observed(w, draft)
    assert got.gh_pr_state == "closed" and got.last_synced_at == NOW


def test_a_decline_close_retries_until_the_terminal_receipt_lands(
    tmp_path: Path,
) -> None:
    """Regression (#534 r4): the decline path wrote CLOSED_KEY even when
    the terminal stamp was refused, so the sweep skipped the decision
    forever and the close was never reconciled. The decline itself stays
    recorded (the owner is never asked again), but the close
    reconciliation retries — and the retry's read sees the PR already
    closed, so nothing is commented on or closed twice."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.REJECTED)
    refusing = _TerminalRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "waiting"
    assert w.gh.prs[0].state == "closed" and len(w.gh.comments) == 1
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(CLOSED_KEY)
    assert _observed(w, draft).status is DossierStatus.PR_OPEN
    # Retryable: the next pass reconciles the already-closed PR.
    (out,) = w.sweep()
    assert out.action == "closed"
    assert len(w.gh.comments) == 1
    got = _observed(w, draft)
    assert got.status is DossierStatus.KEPT
    assert got.gh_pr_state == "closed" and got.last_synced_at == NOW
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(CLOSED_KEY)


# ---- the lifecycle write is itself conditional (#534 r5) --------------------


class _ReassignAfterTerminalCAS:
    """Delegates to the real store; the moment a terminal observation
    lands for the asked-about PR, the same draft id is reassigned to
    PR #8 with a pr_open lifecycle and a newer verified open stamp —
    the interleave the r4 fixtures missed because they raced before
    the CAS, not after it."""

    def __init__(self, inner: DossierDraftStore) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        landed = self._inner.record_terminal_observation(draft)
        if landed:
            current = self._inner.get(str(draft.id))
            assert current is not None
            self._inner.save(
                current.model_copy(
                    update={
                        "pr_number": 8,
                        "pr_url": "https://github.test/pr/8",
                        "gh_pr_state": "open",
                        "last_synced_at": NOW + timedelta(minutes=1),
                    }
                )
            )
        return landed


def test_a_post_cas_reassignment_survives_an_approved_merge(tmp_path: Path) -> None:
    """Regression (#534 r5, Dot fixture 1 of 3): the terminal CAS lands,
    then the draft is reassigned to PR #8 before the lifecycle write.
    The r4 check-then-save overwrote #8's record with MERGED from #7's
    evidence. The #7 merge still settles on the ask; the reassigned
    draft is not this merge's to touch, and the reconcile marker the
    ask carries clears as superseded without touching it either."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    reassigning = _ReassignAfterTerminalCAS(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=reassigning)
    assert out.action == "merged"
    assert w.gh.merged and w.status(decision) == DecisionStatus.EXECUTED
    got = _observed(w, draft)
    assert got.pr_number == 8 and got.pr_url == "https://github.test/pr/8"
    assert got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state == "open" and got.last_synced_at == NOW + timedelta(minutes=1)
    # The reconciliation the ask carries sees the supersession and
    # clears without touching the draft or merging again.
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    (out,) = w.sweep()
    assert out.action == "gone"
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert len(w.gh.merged) == 1
    got = _observed(w, draft)
    assert got.pr_number == 8 and got.status is DossierStatus.PR_OPEN


def test_a_post_cas_reassignment_survives_a_hand_merge(tmp_path: Path) -> None:
    """Regression (#534 r5, Dot fixture 2 of 3): the same interleave on
    the sweep's pending path — the PR was merged by hand, the terminal
    CAS lands, the draft is reassigned, and the lifecycle write must
    not mark PR #8's record MERGED on PR #7's evidence."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    reassigning = _ReassignAfterTerminalCAS(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=reassigning)
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    got = _observed(w, draft)
    assert got.pr_number == 8 and got.pr_url == "https://github.test/pr/8"
    assert got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state == "open" and got.last_synced_at == NOW + timedelta(minutes=1)


def test_a_post_cas_reassignment_survives_a_decline(tmp_path: Path) -> None:
    """Regression (#534 r5, Dot fixture 3 of 3): the decline closes the
    PR and the terminal CAS lands, then the draft is reassigned before
    the KEPT write. The reassigned record must not become KEPT, and
    CLOSED_KEY must not be written over an uncompleted lifecycle — the
    decline itself stands (the owner is never asked again) and the
    reconciliation stays retryable, without a second comment or close."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.REJECTED)
    reassigning = _ReassignAfterTerminalCAS(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=reassigning)
    assert out.action == "waiting"
    assert w.gh.prs[0].state == "closed" and len(w.gh.comments) == 1
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(CLOSED_KEY)
    got = _observed(w, draft)
    assert got.pr_number == 8 and got.status is DossierStatus.PR_OPEN
    assert got.gh_pr_state == "open"
    # Retryable and quiet: the next pass adds no comment, touches nothing.
    (out,) = _sweep_at(w, NOW, dossier_store=reassigning)
    assert out.action == "waiting"
    assert len(w.gh.comments) == 1
    got = _observed(w, draft)
    assert got.pr_number == 8 and got.status is DossierStatus.PR_OPEN


def test_a_merge_whose_receipt_failed_is_reconciled_by_a_later_sweep(
    tmp_path: Path,
) -> None:
    """Regression (#534 r5, Dot fixture 4): the crew merge lands but the
    terminal receipt is refused (a transient store failure). The merge
    effect is recorded on the ask (EXECUTED) with a reconcile marker;
    the draft stays PR_OPEN. A later sweep with a working store picks
    the ask up again, re-reads the PR read-only — never a second
    merge — and finishes the receipt and the lifecycle, clearing the
    marker."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    refusing = _TerminalRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "merged"
    assert w.status(decision) == DecisionStatus.EXECUTED
    assert len(w.gh.merged) == 1
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state is None
    # A later sweep reconciles from the read alone.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(w.gh.merged) == 1
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED
    assert got.gh_pr_state == "merged" and got.last_synced_at == NOW
    assert got.merged_at == NOW


class _TransitionRefusingStore:
    """Delegates everything to the real store except the lifecycle
    transition, which always refuses — Dot's forced-transient-refusal
    probe (#534 r6)."""

    def __init__(self, inner: DossierDraftStore) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def transition_lifecycle(self, *args: Any, **kwargs: Any) -> bool:
        return False


def test_a_hand_merge_whose_transition_fails_is_reconciled_by_a_later_sweep(
    tmp_path: Path,
) -> None:
    """Regression (#534 r6, Dot probe): a pending ask whose PR was merged
    by hand — the terminal CAS lands, but the lifecycle transition is
    refused (forced). The r5 branches ignored that return and settled
    the ask with no marker, stranding the draft PR_OPEN forever. The
    refusal now records the same read-only reconciliation the crew-merge
    path got in r5, written before the settle, and a later sweep
    finishes the draft's lifecycle without merging or re-asking."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    refusing = _TransitionRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state == "merged"
    # A later sweep reconciles from the read alone: no merge, no re-ask,
    # and the owner's settled answer is not reopened.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED and got.gh_pr_state == "merged"


def test_an_approved_hand_merge_whose_transition_fails_is_reconciled(
    tmp_path: Path,
) -> None:
    """Regression (#534 r6, Dot probe): the same forced transition
    refusal on the approved path's own hand-merge branch in
    merge_dossier_pr. The ask settles EXECUTED on the recorded merge,
    the marker is written before that settle, and a later sweep
    reconciles the draft read-only — never a crew merge."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    refusing = _TransitionRefusingStore(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=refusing)
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state == "merged"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.gh.merged == []
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED and got.gh_pr_state == "merged"


class _SettleRefusingStore:
    """Delegates to the real decision store; the first EXECUTED settle
    raises, as if the process died between the reconcile marker write
    and the status settle (#534 r6). The settle has been performed by
    different writes over the rounds — update_status, then the
    guarded and marked CAS writes (#534 r9) — and the refusal follows
    whichever write performs it; the assertions it feeds are
    unchanged."""

    def __init__(self, inner: DecisionStore) -> None:
        self._inner = inner
        self.refusals = 1

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _refuse(self, status: DecisionStatus | None) -> None:
        if status is DecisionStatus.EXECUTED and self.refusals:
            self.refusals -= 1
            raise RuntimeError("the settle write was lost")

    def update_status(self, decision_id: Any, status: DecisionStatus, **kw: Any) -> Any:
        self._refuse(status)
        return self._inner.update_status(decision_id, status, **kw)

    def settle_guarded(self, decision_id: Any, **kw: Any) -> Any:
        self._refuse(kw.get("target_status"))
        return self._inner.settle_guarded(decision_id, **kw)

    def settle_marked(self, decision_id: Any, **kw: Any) -> Any:
        self._refuse(kw.get("target_status"))
        return self._inner.settle_marked(decision_id, **kw)


def test_a_crew_merge_marker_survives_a_lost_settle_write(tmp_path: Path) -> None:
    """Regression (#534 r6, Dot probe; r7, Dot HOLD point 1): the crew
    merge lands, its receipt is refused (so the reconcile marker is
    written), and then the EXECUTED settle itself is lost — the failure
    between the two writes. The marker + still-APPROVED ask must route
    the next pass to the reconciling pass, which finishes the receipt
    AND the ask's own settle with the cause recorded on the marker
    ("merged") before clearing it. In r6 the reconciling pass cleared
    the marker without settling, and the ask fell back through the
    hand-merge branch, which settled it EXECUTED with the cause
    rewritten to "merged by hand" — the crew's merge relabelled as a
    human's."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    (out,) = _sweep_at(
        w,
        NOW,
        decision_store=_SettleRefusingStore(w.decisions),
        dossier_store=_TransitionRefusingStore(w.dossiers),
    )
    assert out.action == "blocked"
    assert w.gh.merged and len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    marker = stored.model_extra.get(RECONCILE_KEY) if stored and stored.model_extra else None
    assert marker and marker["target_status"] == "executed" and marker["reason"] == "merged"
    assert marker["origin_status"] == "approved"
    assert marker["pr_url"] == w.gh.prs[0].html_url
    assert _observed(w, draft).status is DossierStatus.PR_OPEN
    # The next pass reconciles read-only, finishes the ask's settle
    # with the recorded cause, and only then clears the marker.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged"
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED
    # Nothing is left to do, and nothing is replayed.
    assert w.sweep() == []
    assert len(w.gh.merged) == 1


class _TimedOutSettleRefusingStore:
    """Delegates to the real decision store; the first TIMED_OUT
    settle raises, as if the process died between the reconcile
    marker write and the status settle (#534 r7). As with
    _SettleRefusingStore, the refusal follows whichever write
    performs the settle — since r9, the guarded CAS."""

    def __init__(self, inner: DecisionStore) -> None:
        self._inner = inner
        self.refusals = 1

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _refuse(self, status: DecisionStatus | None) -> None:
        if status is DecisionStatus.TIMED_OUT and self.refusals:
            self.refusals -= 1
            raise RuntimeError("the settle write was lost")

    def update_status(self, decision_id: Any, status: DecisionStatus, **kw: Any) -> Any:
        self._refuse(status)
        return self._inner.update_status(decision_id, status, **kw)

    def settle_guarded(self, decision_id: Any, **kw: Any) -> Any:
        self._refuse(kw.get("target_status"))
        return self._inner.settle_guarded(decision_id, **kw)

    def settle_marked(self, decision_id: Any, **kw: Any) -> Any:
        self._refuse(kw.get("target_status"))
        return self._inner.settle_marked(decision_id, **kw)


def test_a_pending_hand_merge_marker_survives_a_lost_settle_write(tmp_path: Path) -> None:
    """Regression (#534 r7, Dot HOLD point 1, the pending case): a
    pending ask whose PR was merged externally — the lifecycle
    transition is refused, so the marker is written, and then the
    TIMED_OUT settle itself is lost. The marker must carry the
    settlement it owes (target TIMED_OUT, the recorded cause, the
    verified URL), and the next pass must route the still-PENDING
    ask to the reconciling pass, which finishes the draft, settles
    the ask with the recorded cause, and only then clears the
    marker. In r6 a PENDING ask never routed to reconciliation at
    all: the marker stood while the pending branch re-derived the
    settle from a fresh external read, and cleared only on a third
    pass. The recorded cause itself follows #534 r10: the merge was
    observed, its origin unverified — r7 recorded "merged by hand"
    here, an attribution the absence of a crew attempt cannot
    support (Dot HOLD point 2, the inverse)."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = _sweep_at(
        w,
        NOW,
        decision_store=_TimedOutSettleRefusingStore(w.decisions),
        dossier_store=_TransitionRefusingStore(w.dossiers),
    )
    assert out.action == "blocked"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.PENDING
    stored = w.decisions.get(decision.id)
    marker = stored.model_extra.get(RECONCILE_KEY) if stored and stored.model_extra else None
    assert marker and marker["target_status"] == "timed_out"
    assert marker["reason"] == "the dossier PR was merged; origin unverified"
    assert marker["origin_status"] == "pending"
    assert marker["pr_url"] == w.gh.prs[0].html_url
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN and got.gh_pr_state == "merged"
    # One recovered pass finishes everything the marker records.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert stored.resolved_reason == "the dossier PR was merged; origin unverified"
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


class _ReassignToOtherRepoAfterTerminalCAS:
    """Delegates to the real store; the moment a terminal observation
    lands for the asked-about PR, the same draft id is reassigned to
    PR #7 in ANOTHER repo — the same number, its own terminal stamp,
    a pr_open lifecycle. The interleave Dot's r7 fixture names: the
    lifecycle write must bind the identity from the verified read,
    never one re-derived from this mutable record afterwards."""

    def __init__(self, inner: DossierDraftStore) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        landed = self._inner.record_terminal_observation(draft)
        if landed:
            current = self._inner.get(str(draft.id))
            assert current is not None
            self._inner.save(
                current.model_copy(
                    update={
                        "pr_url": "https://github.test/other-repo/pull/7",
                        "gh_pr_state": "merged",
                        "last_synced_at": NOW + timedelta(minutes=1),
                    }
                )
            )
        return landed


def test_a_legacy_ask_identity_switch_after_the_cas_marks_nothing(tmp_path: Path) -> None:
    """Regression (#534 r7, Dot HOLD point 2): a legacy ask (no URL of
    its own) on the pending hand-merge path. The exact #7 read matches
    the original draft and the terminal CAS lands; then the draft id
    is reassigned to another repo's #7, carrying its own terminal
    stamp. In r6 the lifecycle write re-read the NEW draft, bound the
    NEW URL, and marked the other repo's record MERGED. The verified
    read's URL now travels through the evidence and the lifecycle, so
    the reassigned record is refused, the marker records the verified
    URL, and the next pass clears it as superseded — the other repo's
    draft is never touched."""
    w = World(tmp_path)
    draft, decision = w.open()
    legacy = w.decisions.get(decision.id)
    assert legacy is not None
    legacy.pr_url = None
    w.decisions.save(legacy)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    reassigning = _ReassignToOtherRepoAfterTerminalCAS(w.dossiers)
    (out,) = _sweep_at(w, NOW, dossier_store=reassigning)
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    got = _observed(w, draft)
    assert got.pr_url == "https://github.test/other-repo/pull/7"
    assert got.status is DossierStatus.PR_OPEN
    stored = w.decisions.get(decision.id)
    marker = stored.model_extra.get(RECONCILE_KEY) if stored and stored.model_extra else None
    assert marker and marker["pr_url"] == w.gh.prs[0].html_url
    # The next pass sees the draft naming a different PR than the
    # marker recorded: superseded, the marker clears, nothing moves.
    (out,) = w.sweep()
    assert out.action == "gone"
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN
    assert got.pr_url == "https://github.test/other-repo/pull/7"
    assert w.gh.merged == []


def test_a_legacy_ask_without_a_url_reconciles_its_own_pr(tmp_path: Path) -> None:
    """The legacy positive (#534 r7): an ask carrying no URL of its own
    still settles its own PR — the identity comes from the verified
    GitHub read and the linked draft, exactly as before."""
    w = World(tmp_path)
    draft, decision = w.open()
    legacy = w.decisions.get(decision.id)
    assert legacy is not None
    legacy.pr_url = None
    w.decisions.save(legacy)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    got = _observed(w, draft)
    assert got.status is DossierStatus.MERGED and got.gh_pr_state == "merged"


def test_a_reconcile_marker_waits_on_a_linked_draft_with_no_pr_url(tmp_path: Path) -> None:
    """Regression (#534 r7, Claude point 3): _reconcile_merged_dossier
    treated a linked draft with no PR URL as if it "now names a
    different pull request" and cleared the marker as superseded. A
    draft that never carried a URL is its own case: the pass waits,
    says why, and leaves the marker — and the ask — exactly as they
    were."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    stored_draft = w.dossiers.get(str(draft.id))
    assert stored_draft is not None
    w.dossiers.save(stored_draft.model_copy(update={"pr_url": None}))
    stored = w.decisions.get(decision.id)
    assert stored is not None
    extra = dict(stored.model_extra or {})
    extra[RECONCILE_KEY] = {
        "effect": "merged",
        "pr_number": w.gh.prs[0].number,
        "pr_url": w.gh.prs[0].html_url,
        "head_sha": w.gh.prs[0].head_sha,
        "merged_at": NOW.isoformat(),
        "origin_status": "approved",
        "target_status": "executed",
        "reason": "merged",
    }
    stored.__pydantic_extra__ = extra
    w.decisions.save(stored)
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert "no PR URL" in (out.reason or "")
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    assert w.status(decision) == DecisionStatus.APPROVED


def test_a_crew_merge_whose_settle_alone_is_lost_keeps_its_cause(tmp_path: Path) -> None:
    """Regression (#534 r8, Dot HOLD point 1): the crew merge lands and
    BOTH the terminal receipt and the lifecycle transition succeed —
    only the EXECUTED settle is lost. In r7 the marker was written
    only when the receipt or the lifecycle failed, so this ask stood
    APPROVED with no marker, and the next pass took the hand-merge
    branch and settled it EXECUTED with the cause rewritten to
    "merged by hand" — the crew's merge relabelled as a human's. The
    causal marker is now written for every successful crew effect,
    before the receipt, the lifecycle and the settle, and clears only
    once all three are durable, so the recovering pass finishes the
    ask with the recorded cause and never replays the merge."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    (out,) = _sweep_at(w, NOW, decision_store=_SettleRefusingStore(w.decisions))
    assert out.action == "blocked"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    # The receipt and the lifecycle DID land in the first pass.
    assert _observed(w, draft).status is DossierStatus.MERGED
    stored = w.decisions.get(decision.id)
    marker = stored.model_extra.get(RECONCILE_KEY) if stored and stored.model_extra else None
    assert marker and marker["target_status"] == "executed" and marker["reason"] == "merged"
    assert marker["origin_status"] == "approved"
    assert marker["pr_url"] == w.gh.prs[0].html_url
    # The recovering pass finishes the ask with the recorded cause,
    # clears the marker, and never merges a second time.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged"
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert w.sweep() == []
    assert len(w.gh.merged) == 1


class _OwnerRejectsDuringTransition:
    """Delegates to the real dossier store; the moment the recovery
    pass attempts its lifecycle transition, the owner's answer lands
    on the real decision store — REJECTED, with the owner's own
    reason (#534 r8, Dot HOLD point 2)."""

    def __init__(
        self, inner: DossierDraftStore, decisions: DecisionStore, decision_id: Any
    ) -> None:
        self._inner = inner
        self._decisions = decisions
        self._decision_id = decision_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def transition_lifecycle(self, *args: Any, **kwargs: Any) -> bool:
        self._decisions.update_status(
            self._decision_id, DecisionStatus.REJECTED, reason="owner declined"
        )
        return self._inner.transition_lifecycle(*args, **kwargs)


def test_an_owner_answer_landing_mid_recovery_is_preserved(tmp_path: Path) -> None:
    """Regression (#534 r8, Dot HOLD point 2): a pending hand merge
    whose lifecycle transition and TIMED_OUT settle are each refused
    once, so the marker persists. On the recovering pass the owner's
    REJECTED lands during the lifecycle transition — after the pass
    read its (stale) PENDING copy of the ask, before it settles. In
    r7 the pass settled from that stale copy with an unconditional
    update_status, overwriting the owner's answer with TIMED_OUT /
    "merged by hand", and the marker clear was a whole-record save of
    the same stale copy. The recovery's settle and marker clear are
    now one conditional store write guarded by the marker itself:
    it settles only a record still standing at the recorded origin,
    and preserves a terminal owner answer exactly as stored."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = _sweep_at(
        w,
        NOW,
        decision_store=_TimedOutSettleRefusingStore(w.decisions),
        dossier_store=_TransitionRefusingStore(w.dossiers),
    )
    assert out.action == "blocked"
    assert w.status(decision) == DecisionStatus.PENDING
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    # The recovering pass: the owner's answer lands mid-transition.
    racing = _OwnerRejectsDuringTransition(w.dossiers, w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, dossier_store=racing)
    assert out.action == "gone"
    assert w.gh.merged == []
    # The owner's answer stands, with the owner's reason — the
    # recovery finished the draft and cleared its marker, and
    # settled nothing.
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "owner declined"
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED


class _ReassigningGitHub:
    """Wraps the fake GitHub; on the first PR read, the linked draft
    is reassigned to another repo's #7 — carrying its own merged
    receipt — and the read returns THAT repo's merged PR (#534 r8,
    Dot HOLD point 3)."""

    def __init__(self, inner: FakeGitHub, dossiers: DossierDraftStore, draft_id: str) -> None:
        self._inner = inner
        self._dossiers = dossiers
        self._draft_id = draft_id
        self._done = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def get_pull_request(self, number: int) -> PR:
        if not self._done:
            self._done = True
            current = self._dossiers.get(self._draft_id)
            assert current is not None
            self._dossiers.save(
                current.model_copy(
                    update={
                        "pr_url": "https://github.test/other-repo/pull/7",
                        "gh_pr_state": "merged",
                        "last_synced_at": NOW + timedelta(minutes=1),
                    }
                )
            )
            return PR(
                number,
                current.commit_sha,
                "https://github.test/other-repo/pull/7",
                state="closed",
                merged=True,
            )
        return self._inner.get_pull_request(number)


def test_recovery_never_follows_a_reassignment_during_the_read(tmp_path: Path) -> None:
    """Regression (#534 r8, Dot HOLD point 3): a legacy ask (no URL
    of its own) whose hand merge left a marker recording the old
    #7's URL, its settle lost. The recovering pass's first draft
    read still matches the recorded URL — but during the GitHub
    read itself the draft is reassigned to another repo's #7 and
    the read returns that repo's merged PR. In r7 the pass re-derived
    identity from the mutable draft, bound the response to the NEW
    record, and passed the response's URL into the evidence and the
    lifecycle — marking the other repo's draft MERGED. The observed
    response must now match the recorded marker URL before anything
    is stamped or settled, and the recorded URL is what the evidence
    and lifecycle bind: the other draft stays PR_OPEN, the marker
    stands, and only a later pass — seeing the reassignment in its
    first read — clears it as superseded."""
    w = World(tmp_path)
    draft, decision = w.open()
    legacy = w.decisions.get(decision.id)
    assert legacy is not None
    legacy.pr_url = None
    extra = dict(legacy.model_extra or {})
    extra[RECONCILE_KEY] = {
        "effect": "merged",
        "pr_number": w.gh.prs[0].number,
        "pr_url": w.gh.prs[0].html_url,
        "head_sha": w.gh.prs[0].head_sha,
        "merged_at": NOW.isoformat(),
        "origin_status": "pending",
        "target_status": "timed_out",
        "reason": "the dossier PR was merged by hand",
    }
    legacy.__pydantic_extra__ = extra
    w.decisions.save(legacy)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    racing = _ReassigningGitHub(w.gh, w.dossiers, str(draft.id))
    (out,) = _sweep_at(w, NOW, open_github=lambda _p: racing)
    assert out.action == "waiting"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.PENDING
    stored = w.decisions.get(decision.id)
    assert stored is not None and (stored.model_extra or {}).get(RECONCILE_KEY)
    got = _observed(w, draft)
    assert got.status is DossierStatus.PR_OPEN
    assert got.pr_url == "https://github.test/other-repo/pull/7"
    # A later pass sees the reassignment in its first read: the
    # recorded merge stands on the ask alone, the ask's recorded
    # settle is finished, and the other repo's draft is still not
    # this merge's to touch.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "the dossier PR was merged by hand"
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.PR_OPEN
    assert w.gh.merged == []


def test_owner_declines_and_the_pr_is_closed_and_the_dossier_kept(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.REJECTED)
    (out,) = w.sweep()
    assert out.action == "closed"
    assert w.gh.prs[0].state == "closed" and w.gh.merged == []
    assert "declined" in w.gh.comments[0][1]
    assert w.draft_status(draft) == DossierStatus.KEPT
    got = w.decisions.get(decision.id)
    assert got is not None and (got.model_extra or {}).get(CLOSED_KEY)
    # Done once: the next sweep leaves it alone.
    assert w.sweep() == []


@pytest.mark.parametrize("approved", [True, False])
def test_someone_pushed_so_nothing_merges_and_the_owner_is_asked_again(
    tmp_path: Path, approved: bool
) -> None:
    w = World(tmp_path)
    _, decision = w.open()
    if approved:
        w.decide(decision, DecisionStatus.APPROVED)
    w.gh.prs[0].head_sha = "someone-elses-commit"
    (out,) = w.sweep()
    assert out.action == "reasked"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    (again,) = [d for d in w.decisions.list_all() if d.status == DecisionStatus.PENDING]
    assert (again.model_extra or {})[HEAD_SHA_KEY] == "someone-elses-commit"


def test_a_pr_that_changes_more_than_the_dossier_never_merges(tmp_path: Path) -> None:
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.pr_files[w.gh.prs[0].number] = [PATH, "src/app.py"]
    (out,) = w.sweep()
    assert out.action == "blocked" and "src/app.py" in (out.reason or "")
    assert w.gh.merged == []
    got = w.decisions.get(decision.id)
    assert got is not None and got.status == DecisionStatus.APPROVED
    assert "src/app.py" in (got.model_extra or {})[BLOCKED_KEY]


def test_a_merge_freeze_holds_the_merge(tmp_path: Path) -> None:
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    (out,) = w.sweep(frozen=True)
    assert out.action == "waiting" and "frozen" in (out.reason or "")
    assert w.gh.merged == []


def test_branch_protection_refusing_the_merge_is_recorded_once(tmp_path: Path) -> None:
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.refuse_merge = True
    (out,) = w.sweep()
    assert out.action == "blocked" and "GitHub refused" in (out.reason or "")
    got = w.decisions.get(decision.id)
    assert got is not None and got.status == DecisionStatus.APPROVED


def test_a_pr_merged_by_hand_ends_the_ask(tmp_path: Path) -> None:
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    assert w.draft_status(draft) == DossierStatus.MERGED


# ---- the analysis opens the PR; the scheduler wakes the sweep -------------------


def _analysis(tmp_path: Path, *, publish: bool, open_pr: Any) -> tuple[Any, list[DossierDraft]]:
    saved: list[DossierDraft] = []

    def save(d: DossierDraft) -> DossierDraft:
        saved.append(d)
        return d

    deps = AnalysisDeps(
        resolve_tree=lambda _m: tmp_path,
        collect_readings=lambda _m, _r: type("R", (), {"commit_sha": "c0ffee00"})(),  # type: ignore[arg-type,return-value]
        discover=lambda _m, _r: _draft(),
        save_draft=save,
        over_budget=lambda _m: None,
        open_pr=open_pr,
    )
    out = run_dossier_analysis(
        _manifest(publish=publish),
        tenant_id=UUID(TENANT),
        project="demo",
        deps=deps,
        final_attempt=False,
    )
    return out, saved


def test_the_analysis_opens_the_pr_after_storing_the_draft(tmp_path: Path) -> None:
    def open_pr(_m: Manifest, d: DossierDraft) -> DossierDraft:
        return d.model_copy(update={"status": DossierStatus.PR_OPEN, "pr_number": 7})

    out, saved = _analysis(tmp_path, publish=True, open_pr=open_pr)
    assert out.status == "drafted" and "PR #7 open" in out.detail
    assert [d.status for d in saved] == [DossierStatus.DRAFTED, DossierStatus.PR_OPEN]


def test_a_private_dossier_opens_no_pr_and_a_pr_failure_keeps_the_draft(tmp_path: Path) -> None:
    calls: list[str] = []
    out, saved = _analysis(tmp_path, publish=False, open_pr=lambda _m, d: calls.append("x") or d)
    assert calls == [] and len(saved) == 1

    def broken(_m: Manifest, _d: DossierDraft) -> DossierDraft:
        raise GitHubError("server error", status_code=502)

    out, saved = _analysis(tmp_path, publish=True, open_pr=broken)
    assert out.status == "drafted" and "could not be opened" in out.detail
    assert [d.status for d in saved] == [DossierStatus.DRAFTED]


# ---- first-pass settles get the recovery's guards (#534 r9) -------------------


def test_a_first_pass_pending_hand_merge_preserves_a_concurrent_owner_answer(
    tmp_path: Path,
) -> None:
    """Regression (#534 r9, Dot HOLD point 1, the pending case): a
    pending ask whose PR was merged by hand. During the first sweep's
    own lifecycle transition — no failure, no recovery — the owner's
    REJECTED lands on the real decision store. In r8 the recovery
    path had the guarded settle but the first pass did not: its
    unconditional update_status overwrote the owner's answer with
    TIMED_OUT / "merged by hand". The first-pass settle is now the
    same kind of conditional write: it lands only on a record still
    standing at the origin, and a terminal owner answer is preserved
    exactly as stored."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    racing = _OwnerRejectsDuringTransition(w.dossiers, w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, dossier_store=racing)
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "owner declined"
    assert _observed(w, draft).status is DossierStatus.MERGED


def test_a_first_pass_approved_hand_merge_preserves_a_concurrent_owner_answer(
    tmp_path: Path,
) -> None:
    """Regression (#534 r9, Dot HOLD point 1, the approved case): the
    same race on merge_dossier_pr's own already-merged branch. The
    owner's REJECTED lands during the lifecycle transition; the
    first-pass EXECUTED settle must not overwrite it with
    "merged by hand"."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    racing = _OwnerRejectsDuringTransition(w.dossiers, w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, dossier_store=racing)
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "owner declined"
    assert _observed(w, draft).status is DossierStatus.MERGED


class _ReceiptDuringTransition:
    """Delegates to the real dossier store; the moment the crew
    merge's lifecycle transition runs, an independent writer lands a
    later receipt on the stored decision — metadata that owes nothing
    to this pass and must survive its finish (#534 r9, Dot HOLD
    point 2)."""

    def __init__(
        self, inner: DossierDraftStore, decisions: DecisionStore, decision_id: Any
    ) -> None:
        self._inner = inner
        self._decisions = decisions
        self._decision_id = decision_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def transition_lifecycle(self, *args: Any, **kwargs: Any) -> bool:
        fresh = self._decisions.get(self._decision_id)
        assert fresh is not None
        extra = dict(fresh.model_extra or {})
        extra["later_receipt"] = {"effect": "merged", "via": "independent writer"}
        fresh.__pydantic_extra__ = extra
        self._decisions.save(fresh)
        return self._inner.transition_lifecycle(*args, **kwargs)


def test_a_crew_merge_completion_keeps_metadata_written_during_the_finish(
    tmp_path: Path,
) -> None:
    """Regression (#534 r9, Dot HOLD point 2): the normal crew-success
    completion. A later independent receipt lands on the stored
    decision while the pass is finishing. In r8 the settle went
    through update_status but the marker clear was a whole-record
    save of the pass's stale copy, and the receipt was gone from the
    final record. The completion is now the marked single-write CAS:
    it settles and clears the marker as a patch of the freshly read
    record, so nothing written during the finish is dropped."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    racing = _ReceiptDuringTransition(w.dossiers, w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, dossier_store=racing)
    assert out.action == "merged"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged"
    assert (stored.model_extra or {}).get("later_receipt") == {
        "effect": "merged",
        "via": "independent writer",
    }
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED


class _MarkerReplacedDuringTransition:
    """Delegates to the real dossier store; the moment the crew
    merge's lifecycle transition runs, another writer replaces the
    reconcile marker with its own — the finishing pass no longer
    owns the recovery (#534 r9, Dot HOLD point 2)."""

    REPLACEMENT = {
        "effect": "merged",
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "head_sha": "another-writers-head",
        "merged_at": NOW.isoformat(),
        "origin_status": "approved",
        "target_status": "executed",
        "reason": "merged",
    }

    def __init__(
        self, inner: DossierDraftStore, decisions: DecisionStore, decision_id: Any
    ) -> None:
        self._inner = inner
        self._decisions = decisions
        self._decision_id = decision_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def transition_lifecycle(self, *args: Any, **kwargs: Any) -> bool:
        fresh = self._decisions.get(self._decision_id)
        assert fresh is not None
        extra = dict(fresh.model_extra or {})
        extra[RECONCILE_KEY] = dict(self.REPLACEMENT)
        fresh.__pydantic_extra__ = extra
        self._decisions.save(fresh)
        return self._inner.transition_lifecycle(*args, **kwargs)


def test_a_crew_merge_finish_refuses_a_replaced_marker(tmp_path: Path) -> None:
    """Regression (#534 r9, Dot HOLD point 2): the marker the crew
    pass wrote is replaced by another writer mid-finish. In r8 the
    pass settled unconditionally and its whole-record clear then
    erased the replacement marker as well. The marked CAS refuses:
    this pass settles nothing, clears nothing, and the replacement
    marker stands for the pass that owns it."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    racing = _MarkerReplacedDuringTransition(w.dossiers, w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, dossier_store=racing)
    assert out.action == "waiting"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert (stored.model_extra or {}).get(RECONCILE_KEY) == (
        _MarkerReplacedDuringTransition.REPLACEMENT
    )
    assert _observed(w, draft).status is DossierStatus.MERGED


class _MarkerWriteRefusingStore:
    """Delegates to the real decision store; the first write carrying
    the reconcile marker is refused, as if the process died on that
    exact write — after the crew's merge had already landed
    (#534 r9, Dot HOLD point 3)."""

    def __init__(self, inner: DecisionStore) -> None:
        self._inner = inner
        self.refusals = 1

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def save(self, decision: Decision) -> None:
        if self.refusals and (decision.model_extra or {}).get(RECONCILE_KEY):
            self.refusals -= 1
            raise RuntimeError("the marker write was lost")
        return self._inner.save(decision)

    def patch_extra(self, decision_id: Any, changes: dict[str, Any], **kw: Any) -> Any:
        if self.refusals and changes.get(RECONCILE_KEY):
            self.refusals -= 1
            raise RuntimeError("the marker write was lost")
        return self._inner.patch_extra(decision_id, changes, **kw)


def test_a_crew_merge_whose_marker_write_is_lost_is_never_called_a_hand_merge(
    tmp_path: Path,
) -> None:
    """Regression (#534 r9, Dot HOLD point 3): the crew merge lands,
    but the reconcile marker write itself is refused — the one
    window r8 left open. In r8 no marker existed, so the next pass
    took the hand-merge branch and settled the ask EXECUTED with
    resolved_reason "merged by hand" for what was the crew's merge.
    Before the possible external effect the pass now persists a
    fenced attempt tied to the exact PR number and head; the attempt
    survives the lost marker write, and the observing pass settles
    with the crew's cause — never resending, never asserting a hand
    merge it has no evidence for."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    refusing = _MarkerWriteRefusingStore(w.decisions)
    (out,) = _sweep_at(w, NOW, decision_store=refusing)
    assert out.action == "blocked"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None and not (stored.model_extra or {}).get(RECONCILE_KEY)
    attempt = (stored.model_extra or {}).get("dossier_merge_attempt")
    assert attempt and attempt["pr_number"] == w.gh.prs[0].number
    assert attempt["head_sha"] == w.gh.prs[0].head_sha
    # The next pass observes the merged PR and finishes the ask with
    # the crew's recorded cause; nothing is merged a second time.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged"
    assert not (stored.model_extra or {}).get("dossier_merge_attempt")
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


def test_a_waiting_dossier_ask_wakes_the_pr_review_sweep() -> None:
    from minions.jobs import JobKind
    from minions.jobs.fake import FakeJobStore

    store = FakeJobStore()
    tid = UUID(TENANT)
    project = ProjectInput(tenant_id=tid, project="demo", created_at=NOW - timedelta(days=3))
    materialize_jobs(store, SchedulerInputs(projects=[project], tenants=[TenantInput(tid)]), NOW)
    assert not [j for j in store.all() if j.kind == JobKind.PR_REVIEW]
    materialize_jobs(
        store,
        SchedulerInputs(projects=[project], tenants=[TenantInput(tid, dossier_waiting=1)]),
        NOW,
    )
    assert [j for j in store.all() if j.kind == JobKind.PR_REVIEW]


# ---- the merge attempt is a claim; attribution stays honest (#534 r10) -------


class _OwnerRejectsBeforeAttemptCommit:
    """Delegates to the real decision store; the moment a pass tries
    to commit its merge attempt, the owner's rejection lands first —
    before the attempt write itself (#534 r10, Dot HOLD point 1)."""

    def __init__(self, inner: DecisionStore, decision_id: Any) -> None:
        self._inner = inner
        self._decision_id = decision_id
        self.fired = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def patch_extra(self, decision_id: Any, changes: dict[str, Any], **kw: Any) -> Any:
        if not self.fired and changes.get(ATTEMPT_KEY):
            self.fired = True
            self._inner.update_status(
                self._decision_id, DecisionStatus.REJECTED, reason="owner withdrew"
            )
        return self._inner.patch_extra(decision_id, changes, **kw)


def test_an_owner_rejection_before_the_attempt_commit_stops_the_merge(
    tmp_path: Path,
) -> None:
    """Regression (#534 r10, Dot HOLD point 1): the r9 attempt fence
    was a plain guarded patch — it checked the tenant and nothing
    else, and its caller ignored the patched record it returned. An
    owner rejection landing in the very write that commits the
    attempt left the record REJECTED, and the pass merged anyway:
    the fake GitHub recorded the merge of a withdrawn ask. The
    pre-send claim is now a CAS in that same write: it lands only
    while the stored record still stands APPROVED, still names this
    project and linked draft, and carries no unconsumed attempt —
    the loser refuses before any external effect. No lock is held
    across the network call; the claim is the last write before it."""
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    racing = _OwnerRejectsBeforeAttemptCommit(w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, decision_store=racing)
    assert racing.fired
    assert out.action == "waiting"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.REJECTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "owner withdrew"
    assert not (stored.model_extra or {}).get(ATTEMPT_KEY)


def test_a_second_claim_while_an_attempt_stands_refuses(tmp_path: Path) -> None:
    """Regression (#534 r10, Dot HOLD point 1, the unconsumed-attempt
    leg): an attempt already standing on the record — a previous
    pass's claim whose outcome was never consumed — refuses a new
    claim outright. In r9 the second pass simply overwrote the
    attempt and merged, so two passes could each believe they held
    the one claim on the same effect."""
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    pr = w.gh.prs[0]
    standing = {
        "effect": "merge_attempt",
        "state": "intent",
        "pr_number": pr.number,
        "pr_url": pr.html_url,
        "head_sha": pr.head_sha,
        "recorded_at": NOW.isoformat(),
    }
    assert (
        w.decisions.patch_extra(decision.id, {ATTEMPT_KEY: standing}, expect_tenant=TENANT)
        is not None
    )
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert (stored.model_extra or {})[ATTEMPT_KEY] == standing


class _CrashBeforeSendGitHub(FakeGitHub):
    """The process dies after the attempt is recorded but before the
    merge request is ever sent (#534 r10, Dot HOLD point 2)."""

    def merge_pull_request(self, **_: Any) -> bool:
        raise RuntimeError("simulated crash before the merge was sent")


def test_a_crash_after_the_intent_leaves_an_external_merge_unattributed(
    tmp_path: Path,
) -> None:
    """Regression (#534 r10, Dot HOLD point 2): intent is not proof
    of effect. The attempt is recorded, the process dies before the
    merge request is sent (zero merge calls), an external actor
    merges the PR — and in r9 the observing pass read the standing
    intent and settled the ask EXECUTED / "merged": crew causality
    inferred from an intent that never reached the wire. The
    observed outcome and the attribution are now recorded
    separately: the merge is a fact (the draft reconciles to
    MERGED, the ask settles), and the attempt is preserved as
    UNKNOWN origin — never upgraded to the crew's cause on intent
    alone."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh = _CrashBeforeSendGitHub(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "blocked"  # the crash surfaces; nothing was sent
    assert w.gh.merged == []
    stored = w.decisions.get(decision.id)
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY) if stored else None
    assert attempt and attempt.get("state") == "intent"
    # An external actor merges the PR; the crew never sent anything.
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged; origin unverified"
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY)
    assert attempt and attempt.get("state") == "unknown"
    assert attempt.get("origin") == "unknown"
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


class _MergeThen502GitHub(FakeGitHub):
    """The merge lands, but the response is lost — the call raises a
    502 as if the request had failed (#534 r10, Dot HOLD point 3)."""

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        self.merged.append((number, sha))
        pr = self.get_pull_request(number)
        pr.merged, pr.state = True, "closed"
        raise GitHubError("response lost", status_code=502)


def test_an_ambiguous_merge_response_is_never_called_a_hand_merge(
    tmp_path: Path,
) -> None:
    """Regression (#534 r10, Dot HOLD point 3; expectation corrected
    in r11, Dot HOLD point 1): a 502 after the merge actually
    landed is not proof of refusal. In r9 the handler treated every
    GitHubError alike: it cleared the attempt, and the next pass —
    finding a merged PR and no attempt — settled the ask "merged
    by hand" over the crew's one real effect. An ambiguous response
    (a 5xx, a transport loss) now keeps the attempt, marked SENT,
    for read-only reconciliation, and the uncertain effect is never
    resent. But the r10 expectation — the next pass credits the
    crew — asserted a cause the record cannot support (#534 r11):
    a sent attempt is only a possible effect, and its record is
    identical when the endpoint never applied the request at all,
    so the observation settles with the origin UNVERIFIED and the
    attempt preserved as the unknown trace. Only a success response
    durably bound to the attempt (its confirmed state) credits the
    crew."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh = _MergeThen502GitHub(prs=w.gh.prs, pr_files=w.gh.pr_files)
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY) if stored else None
    assert attempt and attempt.get("state") == "sent"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged; origin unverified"
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY)
    assert attempt and attempt.get("state") == "unknown"
    assert attempt.get("origin") == "unknown"
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


def test_a_pending_external_merge_records_no_human_attribution(tmp_path: Path) -> None:
    """Regression (#534 r10, Dot HOLD point 2, the inverse): a
    pending ask whose PR was merged externally, with no crew attempt
    anywhere in the story. Absence of intent is not evidence of a
    human either — in r9 the sweep settled the ask TIMED_OUT with
    "the dossier PR was merged by hand", an attribution it had no
    evidence for. The outcome (merged) is recorded; the origin is
    recorded as unverified."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.TIMED_OUT
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert stored.resolved_reason == "the dossier PR was merged; origin unverified"
    assert _observed(w, draft).status is DossierStatus.MERGED


def test_an_approved_external_merge_without_an_attempt_is_unattributed(
    tmp_path: Path,
) -> None:
    """Regression (#534 r10, Dot HOLD point 2, the legacy case): an
    approved ask, a merged PR, and no attempt on the record at all —
    a record written before attempts existed, or one whose writes
    were lost. In r9 the observing pass asserted "merged by hand"
    from the absence alone. The merge is observed and settled; the
    origin stays unverified."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged; origin unverified"
    assert _observed(w, draft).status is DossierStatus.MERGED


# ---- attribution is proven or unknown; the claim binds the pin (#534 r11) ----


class _Unapplied502GitHub(FakeGitHub):
    """The merge endpoint sees one request and answers 502 WITHOUT
    applying it: the PR stays open and no crew effect exists
    anywhere (#534 r11, Dot HOLD point 1)."""

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        self.merge_calls.append((number, sha))
        raise GitHubError("response lost", status_code=502)


def test_a_sent_but_unapplied_attempt_never_credits_the_crew(tmp_path: Path) -> None:
    """Regression (#534 r11, Dot HOLD point 1): a sent request is
    only a possible effect, not actor evidence. The endpoint saw
    one request, returned 502 without applying it; the PR stayed
    open with zero crew effects. An external actor later merges the
    same exact head — and in r10 the sweep read the standing SENT
    attempt, settled EXECUTED / "merged" and cleared the attempt:
    the crew credited with a merge it provably did not effect. The
    same observation must be origin unverified for both
    real-effect/response-lost and no-effect/response-lost unless a
    success response durably bound to this attempt (or another
    authoritative receipt) exists. The uncertain attempt is kept as
    the trace, never resent."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    gh = _Unapplied502GitHub(prs=w.gh.prs, pr_files=w.gh.pr_files)
    gh.merge_calls = []
    w.gh = gh
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert gh.merge_calls == [(w.gh.prs[0].number, w.gh.prs[0].head_sha)]
    assert w.gh.prs[0].merged is False
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY) if stored else None
    assert attempt and attempt.get("state") == "sent"
    # An external actor merges the same exact head.
    w.gh.prs[0].merged, w.gh.prs[0].state = True, "closed"
    (out,) = w.sweep()
    assert out.action == "gone"
    assert len(gh.merge_calls) == 1  # the uncertain effect is never resent
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged; origin unverified"
    attempt = (stored.model_extra or {}).get(ATTEMPT_KEY)
    assert attempt and attempt.get("state") == "unknown"
    assert attempt.get("origin") == "unknown"
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


class _PinChangesBeforeClaim:
    """Delegates to the real decision store; the moment a pass tries
    to commit its merge claim, the stored approval's pinned head is
    updated to a newly pinned head on the same approved decision and
    draft (#534 r11, Dot HOLD point 2)."""

    def __init__(self, inner: DecisionStore, decision_id: Any) -> None:
        self._inner = inner
        self._decision_id = decision_id
        self.fired = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def patch_extra(self, decision_id: Any, changes: dict[str, Any], **kw: Any) -> Any:
        if not self.fired and kw.get("expect_absent") and changes.get(ATTEMPT_KEY):
            self.fired = True
            self._inner.patch_extra(
                self._decision_id,
                {HEAD_SHA_KEY: "newly-pinned-head"},
                expect_tenant=TENANT,
            )
        return self._inner.patch_extra(decision_id, changes, **kw)


def test_a_changed_approval_pin_before_the_claim_refuses_the_merge(
    tmp_path: Path,
) -> None:
    """Regression (#534 r11, Dot HOLD point 2): the claim must bind
    the exact approval it sends on. In r10 the claim guarded status,
    tenant, project, draft and attempt-absence — but not the stored
    PR number, URL, head or target path, so a pin updated in the
    claim's own write window left the claim standing and the pass
    merged on the stale copy's head. Every exact persisted pin field
    (including a legacy absent-vs-present URL) is part of the same
    CAS: a mismatch refuses the claim before any external effect."""
    w = World(tmp_path)
    _, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    racing = _PinChangesBeforeClaim(w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, decision_store=racing)
    assert racing.fired
    assert out.action == "waiting"
    assert w.gh.merged == []
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert (stored.model_extra or {}).get(HEAD_SHA_KEY) == "newly-pinned-head"
    assert not (stored.model_extra or {}).get(ATTEMPT_KEY)


class _ReplacesAttemptDuringMerge(FakeGitHub):
    """A successful merge on the wire; while the response is in
    flight, another writer installs a replacement attempt — same PR,
    another head — on the stored decision (#534 r11, Dot HOLD
    point 3)."""

    REPLACEMENT = {
        "effect": "merge_attempt",
        "attempt_id": "replacement-attempt",
        "state": "intent",
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "head_sha": "another-head",
        "recorded_at": NOW.isoformat(),
    }

    def __init__(self, decisions: DecisionStore, decision_id: Any, **kw: Any) -> None:
        super().__init__(**kw)
        self._decisions = decisions
        self._decision_id = decision_id

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        self._decisions.patch_extra(
            self._decision_id,
            {ATTEMPT_KEY: dict(self.REPLACEMENT)},
            expect_tenant=TENANT,
        )
        return super().merge_pull_request(number=number, commit_title=commit_title, sha=sha)


def test_a_replacement_attempt_survives_a_stale_passes_finish(tmp_path: Path) -> None:
    """Regression (#534 r11, Dot HOLD point 3): attempt transitions
    are per-attempt CAS writes, not tenant-only patches of a stale
    copy. In r10 a replacement attempt installed during the merge
    response was overwritten by the old copy's state patch and then
    erased by the finish's marker/settle clear: final attempt None.
    Every transition — state progression, definitive-failure clear,
    reconcile marker install and settlement/cleanup — is guarded by
    the exact current attempt (a unique attempt id; for a legacy
    attempt with no id, scoped marker equality), so the stale pass
    settles its own confirmed effect and clears its own marker, and
    the replacement attempt stands preserved, unchanged."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    w.gh = _ReplacesAttemptDuringMerge(
        w.decisions, decision.id, prs=w.gh.prs, pr_files=w.gh.pr_files
    )
    (out,) = w.sweep()
    assert out.action == "merged"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None and stored.resolved_reason == "merged"
    assert (stored.model_extra or {}).get(ATTEMPT_KEY) == (_ReplacesAttemptDuringMerge.REPLACEMENT)
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED


# ---- the finish and the recovery stay bound to their own pin and attempt (#534 r12) ----


class _RepinsApprovalDuringMerge(FakeGitHub):
    """A successful merge on the wire; while the response is in
    flight, a real decision-store patch re-pins the stored approval
    to a new head and installs that approval's own merge attempt
    (#534 r12, Dot HOLD point 1)."""

    NEW_ATTEMPT = {
        "effect": "merge_attempt",
        "attempt_id": "new-approval-attempt",
        "state": "intent",
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "head_sha": "new-head",
        "recorded_at": NOW.isoformat(),
    }

    def __init__(self, decisions: DecisionStore, decision_id: Any, **kw: Any) -> None:
        super().__init__(**kw)
        self._decisions = decisions
        self._decision_id = decision_id

    def merge_pull_request(
        self, *, number: int, commit_title: str | None = None, sha: str | None = None, **_: Any
    ) -> bool:
        self._decisions.patch_extra(
            self._decision_id,
            {HEAD_SHA_KEY: "new-head", ATTEMPT_KEY: dict(self.NEW_ATTEMPT)},
            expect_tenant=TENANT,
        )
        return super().merge_pull_request(number=number, commit_title=commit_title, sha=sha)


def test_a_repinned_approval_is_not_settled_by_the_old_merge(tmp_path: Path) -> None:
    """Regression (#534 r12, Dot HOLD point 1): during a successful
    merge of the pinned head, the stored approval is re-pinned to a
    new head and a new attempt is installed on it. In r11 the old
    response preserved the new attempt but settled the NEW-head
    approval EXECUTED / "merged": the finish's fallback settle
    carried no pin guard, so an effect on the old approval closed
    the approval that replaced it. The finish's settles are guarded
    by the exact pin the pass merged on; when the pin has moved,
    the old effect is recorded in its own scoped receipt — the
    reconcile marker, carrying the old head — and the standing
    approval and its attempt are preserved untouched. The recovery
    that later finishes the recorded merge's draft legs likewise
    never applies the marker's settle to the re-pinned approval."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    old_head = w.gh.prs[0].head_sha
    w.gh = _RepinsApprovalDuringMerge(
        w.decisions, decision.id, prs=w.gh.prs, pr_files=w.gh.pr_files
    )
    (out,) = w.sweep()
    assert out.action == "waiting"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert (stored.model_extra or {}).get(HEAD_SHA_KEY) == "new-head"
    assert (stored.model_extra or {}).get(ATTEMPT_KEY) == (_RepinsApprovalDuringMerge.NEW_ATTEMPT)
    # The old effect stands recorded in its own scoped receipt.
    marker = (stored.model_extra or {}).get(RECONCILE_KEY)
    assert marker and marker["head_sha"] == old_head
    assert marker["attempt"]["head_sha"] == old_head
    assert _observed(w, draft).status is DossierStatus.MERGED
    # The recovery finishes the recorded merge's draft legs and
    # clears the marker, but the re-pinned approval is not the
    # marker's to settle: it stands, with its own attempt.
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.APPROVED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert (stored.model_extra or {}).get(HEAD_SHA_KEY) == "new-head"
    assert (stored.model_extra or {}).get(ATTEMPT_KEY) == (_RepinsApprovalDuringMerge.NEW_ATTEMPT)
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)


def _marker_after_a_refused_transition(w: World, decision: Decision) -> dict[str, Any]:
    """Run the crew merge with the lifecycle transition refused, so
    the reconcile marker persists with its originating attempt
    standing (#534 r12 setup)."""
    (out,) = _sweep_at(w, NOW, dossier_store=_TransitionRefusingStore(w.dossiers))
    assert out.action == "merged"
    assert len(w.gh.merged) == 1
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    marker = (stored.model_extra or {}).get(RECONCILE_KEY)
    assert marker
    return marker


def test_a_recovery_clears_only_the_attempt_its_marker_was_recorded_under(
    tmp_path: Path,
) -> None:
    """Regression (#534 r12, Dot HOLD point 2): the crew merge lands,
    the lifecycle refuses, the marker persists — and before the next
    sweep a replacement attempt with a distinct attempt id and a
    different head is installed on the record. In r11 the recovery
    read that replacement as the standing attempt and cleared it
    together with the OLD marker: the replacement was erased by a
    recovery it never belonged to. The marker now binds its
    originating attempt identity; the recovery clears only that
    attempt, never whichever attempt is present at recovery read."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    marker = _marker_after_a_refused_transition(w, decision)
    stored = w.decisions.get(decision.id)
    assert stored is not None
    originating = (stored.model_extra or {}).get(ATTEMPT_KEY)
    assert originating and originating.get("state") == "confirmed"
    # The marker binds the attempt it was recorded under.
    assert marker["attempt"] == originating
    replacement = {
        "effect": "merge_attempt",
        "attempt_id": "replacement-attempt",
        "state": "intent",
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "head_sha": "another-head",
        "recorded_at": NOW.isoformat(),
    }
    w.decisions.patch_extra(decision.id, {ATTEMPT_KEY: dict(replacement)}, expect_tenant=TENANT)
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert (stored.model_extra or {}).get(ATTEMPT_KEY) == replacement
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


def test_a_recovery_clears_its_own_markers_attempt_when_it_still_stands(
    tmp_path: Path,
) -> None:
    """Control (#534 r12, Dot HOLD point 2): with no replacement
    installed, the recovery finishes the recorded merge and clears
    the marker together with the very attempt the marker was
    recorded under — the binding scopes the clear, it does not
    disable it."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    _marker_after_a_refused_transition(w, decision)
    (out,) = w.sweep()
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert not (stored.model_extra or {}).get(ATTEMPT_KEY)
    assert _observed(w, draft).status is DossierStatus.MERGED
    assert w.sweep() == []


class _ReplacesAttemptDuringMarkedSettle:
    """Delegates to the real decision store; the moment the
    recovery's marked finish runs, another writer installs a
    replacement attempt before the guarded write executes
    (#534 r12, Dot HOLD point 2, the during-finish case)."""

    REPLACEMENT = {
        "effect": "merge_attempt",
        "attempt_id": "replacement-attempt",
        "state": "intent",
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "head_sha": "another-head",
        "recorded_at": NOW.isoformat(),
    }

    def __init__(self, inner: DecisionStore, decision_id: Any) -> None:
        self._inner = inner
        self._decision_id = decision_id
        self.fired = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def settle_marked(self, decision_id: Any, **kw: Any) -> Any:
        if not self.fired:
            self.fired = True
            self._inner.patch_extra(
                self._decision_id,
                {ATTEMPT_KEY: dict(self.REPLACEMENT)},
                expect_tenant=TENANT,
            )
        return self._inner.settle_marked(decision_id, **kw)


def test_a_recovery_preserves_a_replacement_installed_during_its_finish(
    tmp_path: Path,
) -> None:
    """Pin (#534 r12, Dot HOLD point 2, the during-finish case): a
    replacement attempt installed while the recovery's marked finish
    is in flight refuses the guarded clear, and the finish retries
    without it — the marker and the settle land, the replacement
    stands. The marker binding must not weaken this fence."""
    w = World(tmp_path)
    draft, decision = w.open()
    w.decide(decision, DecisionStatus.APPROVED)
    _marker_after_a_refused_transition(w, decision)
    racing = _ReplacesAttemptDuringMarkedSettle(w.decisions, decision.id)
    (out,) = _sweep_at(w, NOW, decision_store=racing)
    assert racing.fired
    assert out.action == "gone"
    assert w.status(decision) == DecisionStatus.EXECUTED
    stored = w.decisions.get(decision.id)
    assert stored is not None
    assert not (stored.model_extra or {}).get(RECONCILE_KEY)
    assert (stored.model_extra or {}).get(ATTEMPT_KEY) == (
        _ReplacesAttemptDuringMarkedSettle.REPLACEMENT
    )
    assert _observed(w, draft).status is DossierStatus.MERGED
