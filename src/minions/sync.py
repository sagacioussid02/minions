"""GitHub PR state sync — closes the sprint board loop.

When the operator merges a PR on GitHub, nothing tells the local Decision
Store. ``sync_pr_status`` walks every persisted engineer run that has a
``pr_url`` but isn't yet marked merged, hits the GitHub API to learn the
real PR state, and writes back ``pr_state`` / ``merged_at``.

The sprint board reads those fields:
  * ``pr_state == "merged"`` → 📦 Done
  * ``pr_state == "closed"`` (without merge) → 📦 Done (closed without merge)
  * otherwise → 🔍 PR open

One Source of Truth PR 5 task 1 — existence reconciliation. GitHub is the
lifecycle authority, and existence is part of lifecycle:

  * A GitHub **404 is terminal**: the PR does not exist, so the run's
    ``pr_state`` becomes ``"nonexistent"`` and is never retried. Before
    this, a 404 was recorded as a transient ``sync_error`` and the row
    claimed ``pr_state='open'`` forever — a phantom PR that could never
    clear itself.
  * Sync verifies the row's own ``pr_url`` names the manifest's repo
    before looking the number up in it (#169's rule, enforced at sync
    time, not only at save time): a mismatched row is never synced from
    the wrong repo; the mismatch is its ``sync_error``. The mismatch is
    a stable fact about the row — neither the URL nor the manifest's
    repo changes between passes — so it is terminal like a 404
    (RCA-2 R3): the row becomes ``"nonexistent"`` and is never retried,
    instead of erroring (and failing the tenant's pr_sync job, #233)
    on every pass forever.
  * Sync results are **versioned** by GitHub's ``updated_at`` for the PR:
    a result older than the one already recorded is stale and never
    overwrites newer state (an older close/reopen arriving after a newer
    one cannot resurrect it).
  * The same pass refreshes GitHub's own review/check state onto the
    record (``gh_review_state`` / ``gh_check_conclusion``) — GitHub owns
    those facts; Minions owns approvals.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.github.client import GitHubError
from minions.models.decision import DecisionStatus
from minions.pr_url_check import pr_url_mismatch

if TYPE_CHECKING:
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

#: Terminal ``pr_state`` for a PR GitHub says does not exist (404).
PR_STATE_NONEXISTENT = "nonexistent"

#: States sync never re-checks: merged is final on GitHub, and a 404'd PR
#: does not come back (a new PR gets a new number).
TERMINAL_PR_STATES = frozenset({"merged", PR_STATE_NONEXISTENT})

#: The named freshness bound for PR sync (PR 5 task 1): the sync sweeps
#: run at least hourly (scheduler safety net + PR-review loop), so a
#: record whose last successful sync is older than this is *stale* — HQ
#: must show it as stale, and past the bound exact equality with GitHub
#: is required. Inside the bound a truthful stale state is acceptable.
#: The web mirror is ``PR_SYNC_FRESHNESS_MS`` in web/lib/queries.ts.
PR_SYNC_FRESHNESS_BOUND = timedelta(hours=3)


def pr_sync_is_stale(record: EngineerRunRecord, *, now: datetime) -> bool:
    """True when the record's PR facts are outside the freshness bound.

    Never-synced records are stale by definition (their claimed state has
    never been confirmed against GitHub); terminal records are exempt —
    merged/nonexistent cannot change underneath us.
    """
    if record.pr_state in TERMINAL_PR_STATES:
        return False
    if record.last_synced_at is None:
        return True
    return now - record.last_synced_at > PR_SYNC_FRESHNESS_BOUND


@dataclass(frozen=True)
class SyncOutcome:
    decision_id: str
    project: str
    before: str | None  # previous pr_state
    after: str | None  # new pr_state
    error: str | None = None
    pr_url: str | None = None

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass(frozen=True)
class SyncReport:
    outcomes: list[SyncOutcome]

    @property
    def merged(self) -> int:
        return sum(1 for o in self.outcomes if o.after == "merged")

    @property
    def changed(self) -> int:
        return sum(1 for o in self.outcomes if o.changed)

    @property
    def errors(self) -> int:
        return sum(1 for o in self.outcomes if o.error is not None)


def _pr_state_from_response(*, merged: bool, state: str) -> str:
    if merged:
        return "merged"
    if state == "closed":
        return "closed"
    return "open"


def sync_record(
    record: EngineerRunRecord,
    *,
    github: GitHubClient,
    store: EngineerRunStore,
    now: datetime | None = None,
) -> SyncOutcome:
    """Sync a single record. Returns the outcome (changed or unchanged)."""
    if record.pr_number is None:
        return SyncOutcome(
            decision_id=record.decision_id,
            project=record.project,
            before=record.pr_state,
            after=record.pr_state,
            error="no pr_number on record",
        )
    now = now or datetime.now(tz=UTC)
    try:
        pr = github.get_pull_request(record.pr_number)
    except GitHubError as e:
        if e.status_code == 404:
            # Terminal: GitHub says this PR does not exist. Record the
            # nonexistent state (never retried) with the evidence, so HQ
            # stops presenting the row as an open PR and the phantom can
            # clear itself exactly once — here.
            updated = record.model_copy(
                update={
                    "pr_state": PR_STATE_NONEXISTENT,
                    "last_synced_at": now,
                    "sync_error": (
                        f"GitHub returned 404 for PR #{record.pr_number}: "
                        "the pull request does not exist"
                    ),
                }
            )
            store.update(updated)
            return SyncOutcome(
                decision_id=record.decision_id,
                project=record.project,
                before=record.pr_state,
                after=PR_STATE_NONEXISTENT,
            )
        return SyncOutcome(
            decision_id=record.decision_id,
            project=record.project,
            before=record.pr_state,
            after=record.pr_state,
            error=str(e)[:200],
        )
    except Exception as e:  # noqa: BLE001 — sync must not crash on transient errors
        return SyncOutcome(
            decision_id=record.decision_id,
            project=record.project,
            before=record.pr_state,
            after=record.pr_state,
            error=str(e)[:200],
        )

    # Version guard: GitHub's updated_at versions this result. A result
    # older than the one already applied is stale (out-of-order arrival)
    # and must not resurrect a superseded state.
    gh_updated_at: datetime | None = None
    if pr.updated_at:
        try:
            gh_updated_at = datetime.fromisoformat(pr.updated_at.replace("Z", "+00:00"))
        except ValueError:
            gh_updated_at = None
    if (
        gh_updated_at is not None
        and record.pr_github_updated_at is not None
        and gh_updated_at < record.pr_github_updated_at
    ):
        logger.info(
            "sync: ignoring stale result for %s PR #%s (result %s < recorded %s)",
            record.project,
            record.pr_number,
            gh_updated_at,
            record.pr_github_updated_at,
        )
        return SyncOutcome(
            decision_id=record.decision_id,
            project=record.project,
            before=record.pr_state,
            after=record.pr_state,
        )

    new_state = _pr_state_from_response(merged=pr.merged, state=pr.state)
    merged_at: datetime | None = record.merged_at
    if pr.merged and pr.merged_at and merged_at is None:
        try:
            merged_at = datetime.fromisoformat(pr.merged_at.replace("Z", "+00:00"))
        except ValueError:
            merged_at = None

    # GitHub's own review/check state rides along (best effort: a failed
    # read leaves the previously synced values in place rather than
    # failing the lifecycle sync or fabricating a state).
    gh_review_state = record.gh_review_state
    gh_check_conclusion = record.gh_check_conclusion
    requested_at = record.gh_changes_requested_at
    requested_commit = record.gh_changes_requested_commit
    try:
        # Review of #602: the canonical state is the whole review list
        # replayed in submission order (review_state.summarize_reviews), the
        # one rule the repair queue uses too. A webhook delivery only asks
        # for this sync to run sooner; it never writes the state itself.
        from minions.review_state import summarize_reviews

        summary = summarize_reviews(github.list_pull_request_reviews(record.pr_number))
        gh_review_state = summary.state
        requested_commit = summary.requested_on_commit
        requested_at = None
        if summary.requested_at:
            try:
                requested_at = datetime.fromisoformat(summary.requested_at.replace("Z", "+00:00"))
            except ValueError:
                requested_at = None
    except Exception:  # noqa: BLE001 — review state is enrichment, not lifecycle
        logger.debug("sync: review-state read failed for PR #%s", record.pr_number)
    if pr.head_sha:
        conclusion = github.get_commit_check_conclusion(pr.head_sha)
        if conclusion is not None:
            gh_check_conclusion = conclusion

    updated = record.model_copy(
        update={
            "pr_state": new_state,
            # The sync already fetched the PR — keep its real title on the
            # record so HQ lists the PR's own title, not the decision's.
            "pr_title": pr.title or record.pr_title,
            "merged_at": merged_at,
            "last_synced_at": now,
            "sync_error": None,
            "gh_review_state": gh_review_state,
            "gh_changes_requested_at": requested_at,
            "gh_changes_requested_commit": requested_commit,
            "gh_head_sha": pr.head_sha or record.gh_head_sha,
            "gh_check_conclusion": gh_check_conclusion,
            "pr_github_updated_at": gh_updated_at or record.pr_github_updated_at,
        }
    )
    store.update(updated)
    return SyncOutcome(
        decision_id=record.decision_id,
        project=record.project,
        before=record.pr_state,
        after=new_state,
    )


_PR_NUMBER_RE = re.compile(r"/pull/(\d+)")


def _pr_number_from_url(url: str | None) -> int | None:
    if not url:
        return None
    m = _PR_NUMBER_RE.search(url)
    return int(m.group(1)) if m else None


def _backfill_records_from_decisions(
    *,
    store: EngineerRunStore,
    decision_store: DecisionStore,
) -> int:
    """Create stub run records for EXECUTED decisions that don't have one.

    Lets ``sync_pr_status`` work for decisions implemented before the
    EngineerRunStore landed (anything pre-Phase-B.2). Parses ``pr_number``
    from the decision's ``pr_url``.
    """
    existing = {r.decision_id for r in store.list_all()}
    created = 0
    for d in decision_store.list_all():
        if d.status is not DecisionStatus.EXECUTED:
            continue
        if d.pr_url is None:
            continue
        if str(d.id) in existing:
            continue
        pr_number = _pr_number_from_url(d.pr_url)
        if pr_number is None:
            continue
        try:
            store.update(
                EngineerRunRecord(
                    decision_id=str(d.id),
                    project=d.project,
                    # Without the tenant stamp a tenant decision's stub lands
                    # under the founder and never shows on the tenant's board.
                    tenant_id=d.tenant_id,
                    completed_at=datetime.now(tz=UTC),
                    pr_url=d.pr_url,
                    pr_number=pr_number,
                    branch_name=None,  # unknown — pre-store decision
                )
            )
        except Exception as e:  # noqa: BLE001 — one bad row must not sink the sync
            # Typically a run filed under another tenant, which RLS hides from
            # this scope but which still owns the primary key (see migration
            # 0029). The sync carries on with every other PR.
            logger.warning("could not backfill a run record for %s: %s", d.id, e)
            continue
        created += 1
    return created


def _manifest_missing(tenant_id: str | None, project: str, manifests: dict[str, Manifest]) -> str:
    """Name the lookup that failed, so the error says what to fix (#254)."""
    from minions.config.portfolio_per_tenant import manifest_load_error

    broken = manifest_load_error(tenant_id, project)
    if broken:
        return f"tenant manifest for project {project!r} failed to load: {broken}"
    owner = f"tenant {tenant_id}" if tenant_id else "the founder"
    same_name = sorted(m.tenant_id or "founder" for m in manifests.values() if m.name == project)
    hint = (
        f"; a manifest named {project!r} exists for: {', '.join(same_name)}"
        if same_name
        else " (founder manifests come from projects/*.yaml, tenant ones from tenant_projects)"
    )
    return f"manifest not found for project {project!r} under {owner}{hint}"


def sync_pr_status(
    *,
    store: EngineerRunStore,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    manifests: dict[str, Manifest],
    decision_store: DecisionStore | None = None,
    now: datetime | None = None,
) -> SyncReport:
    """Walk every record with a pr_url that isn't yet marked merged.

    ``open_github_client`` is the same factory used by the cron entrypoints
    (CLI's ``_open_github_client``). Records for projects whose manifest is
    no longer active or whose source isn't GitHub are skipped silently.

    When ``decision_store`` is supplied, pre-Phase-B.2 EXECUTED decisions
    (which have a ``pr_url`` on the Decision but no run record) are backfilled
    with a stub record so they participate in the sync.
    """
    if decision_store is not None:
        _backfill_records_from_decisions(store=store, decision_store=decision_store)

    outcomes: list[SyncOutcome] = []
    # Cache one client per (tenant, project) so we don't reopen for each run.
    clients: dict[tuple[str | None, str], GitHubClient | None] = {}
    # ``manifests`` comes from load_active_manifests, which keys tenant
    # manifests "<tenant_id>:<project>" while a run record stores the plain
    # project name. Resolve by (tenant_id, name), as execute_approved does.
    # A name-only lookup missed every tenant run, so tenant PRs never synced
    # (issue #198), and two tenants may share a project name.
    by_tenant_and_name = {(m.tenant_id, m.name): m for m in manifests.values()}

    for record in store.list_all():
        if record.pr_url is None:
            continue
        if record.pr_state in TERMINAL_PR_STATES:
            continue  # terminal — no point re-checking

        manifest = by_tenant_and_name.get((record.tenant_id, record.project))
        if manifest is None:
            outcomes.append(
                SyncOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    before=record.pr_state,
                    after=record.pr_state,
                    error=_manifest_missing(record.tenant_id, record.project, manifests),
                )
            )
            continue
        # Existence rule (PR 5 task 1): never look a PR number up in a
        # repo the row's own URL doesn't name. A mismatch means the
        # reference itself is wrong — syncing it against the manifest's
        # repo could "confirm" a different project's PR with the same
        # number. The mismatch becomes the row's sync_error (surfaced in
        # HQ), and no fetch happens. It is also terminal, like the 404
        # rule (RCA-2 R3): the URL and the manifest's repo are both
        # stable, so a retry can never succeed — the row takes the
        # nonexistent state and leaves the open set, rather than
        # erroring (and failing the tenant's pr_sync job) on every pass.
        mismatch = pr_url_mismatch(record.pr_url, manifest.source.repo)
        if mismatch is not None:
            updated = record.model_copy(
                update={
                    "pr_state": PR_STATE_NONEXISTENT,
                    "last_synced_at": now or datetime.now(tz=UTC),
                    "sync_error": mismatch,
                }
            )
            store.update(updated)
            outcomes.append(
                SyncOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    before=record.pr_state,
                    after=PR_STATE_NONEXISTENT,
                )
            )
            continue
        client_key = (record.tenant_id, record.project)
        if client_key not in clients:
            try:
                clients[client_key] = open_github_client(manifest)
            except Exception as e:  # noqa: BLE001
                clients[client_key] = None
                logger.debug("sync: client open failed for %s: %s", record.project, e)
        gh = clients[client_key]
        if gh is None:
            outcomes.append(
                SyncOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    before=record.pr_state,
                    after=record.pr_state,
                    error="no GitHub client (project may be local-only or repo TBD)",
                )
            )
            continue
        outcomes.append(sync_record(record, github=gh, store=store, now=now))

    # Record each failure on its run, so HQ can say the PR state is stale
    # (#233). Best effort: the report already carries every error.
    by_id = {r.decision_id: r for r in store.list_all()}
    for i, outcome in enumerate(outcomes):
        run = by_id.get(outcome.decision_id)
        if run is None:
            continue
        outcomes[i] = replace(outcome, pr_url=run.pr_url)
        if outcome.error and run.sync_error != outcome.error:
            try:
                store.update(run.model_copy(update={"sync_error": outcome.error}))
            except Exception:  # noqa: BLE001
                logger.debug("could not record sync error on %s", run.decision_id)

    # Best-effort close all the clients we opened.
    for c in clients.values():
        if c is not None:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass

    return SyncReport(outcomes=outcomes)
