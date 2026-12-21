# #548 stage-only integration map

Current main 724df06 (#549). PR4 is enforcement machinery, not a scope/lease authority for normal cadence. PR5 lifecycle/revision decisions (tasks 2 and 4) need agreement before R4 wiring, as captured in the #550 review. Do not mint a parallel lifecycle store or infer independence from optional PlanItem.files/prompts. This branch adds a pure evaluator and fail-closed tests only; it does not enable overlap.

1. At next boundary scheduler/worker keep the pending-proposal latch and launch-mode branch. Only for pilot tenant with an authoritative available-slot snapshot, schedule one planning job under existing ritual key. Under worker lock reread live lifecycle authority and approval state. If a proposal is unresolved, do not propose another; if snapshot or capacity unknown, persist an explicit scoped wait.
2. The existing planner may generate a draft candidate without dispatch when no pending proposal occupies the latch. Proposal submission is useful only if each surviving item has canonical work fingerprint, repository path/dependency claims verified against base SHA, and available budget/capacity. Compare all open/reserved work in authoritative lifecycle, including old PRs, not the latest three summaries. On unproved overlap keep the old normal-mode guard. A surviving proposal must stay pending owner approval during pilot; route through PR5's single proposal revision/writer and existing approval path, stamping evaluated snapshot/base revision and stable slot identity.
3. On approval and claim use PR5's authoritative task/PR revision and decision link; check exact approved revision, current base, scope/occupancy and remaining project/tenant/seat/budget cap against the same transaction that reserves execution. Existing per-wave disjoint check covers only same-plan tasks. Extend enforced patch scope before push plus current-head checks at merge, not just title- or file-hint dedup. Recheck at external PR write, preserving approval policy, retries and backoff.
4. Historical carryover remains linked to original task and sprint. No second lifecycle writer; only report overlap/reason out of authoritative lifecycle rows. Reminders and audit remain separate approved slices.

Acceptance after wiring: held owner-gated older PR plus genuinely independent next item; restart and replay; one durable pending next proposal and no execution before separate approval; approved independent task ships without closing old PR; dependency/scope collision and unknown ownership/cap fail closed; multi-worker same reservation/approval race creates one task/PR.

## Verified against merged PR #551

`SprintLifecycle` and migration 0053 now supply sprint identity, allocated numbers, exact revisions, one pending proposal, boundary close and late-result receipts. The isolated pilot adapter reads the targets from an exact approved PR 5 revision and uses its time window; a draft, superseded revision, other tenant, invalid target set or changed read cannot yield a trusted KPI. It never writes a report or allocates a second number. Only the authorized tenant allowlist permits the read.

0053 does not include enforceable reservations for occupied task scope or agent capacity. Before wiring #548, extend the **existing canonical lifecycle transaction**, not a second sprint store: validate the expected approval revision, lock the tenant/project occupancy domain, persist one fenced claim for each verified task scope/capacity slot, and bind it to the existing job attempt. Enforce the claim at external writes and keep unresolved old PR occupancy until #549 reconciliation or a terminal outcome proves it can be released. Missing evidence keeps the hold; optional planned paths alone are not proof.

The current Postgres store allocates numbers atomically on draft creation, but subsequent state writes and transition receipts are separate calls. Before live approval/dispatch/close wiring, use one compare-and-set transaction for expected state/revision plus receipt. At minimum prove competing approve/revise/reject, close vs dispatch, same draft operation retry, and retry/late-addendum behavior against isolated Postgres. In-memory stage checks do not prove those database races or end-to-end shipping.

### Lifecycle write fence

Postgres now commits a changed lifecycle row, any superseded/new revision records, and the transition receipt in one transaction. It compares the loaded row version within the exact sprint, tenant, and project before any revision or receipt can be written. The version advances even if the database clock does not. An approval racing an edit, or a dispatch racing a boundary close, must reload if its version lost; it must not automatically re-approve newer scope. This changes no live approval authority.

This is not the task-reservation transaction. The claim adapter must still acquire authoritative scope, budget, available capacity and queue lease on the same connection and retain occupancy for unresolved external effects. A shadow sprint or a passed lifecycle fence alone cannot dispatch work.

### Approval and queue fence (isolated staging)

The reservation adapter can now lock the exact canonical sprint and approved
revision and the current project-scoped execute job on the same transaction.
Shadow rows, superseded or blocked sprints, expired windows, stale heartbeats,
and mismatched tenant/project/decision/revision/claim are refused. Deferred
jobs can reuse their attempt count, so claiming also checks the original
claim timestamp. The production handoff still requires a non-reusable
claim identity across all owning workers and reconciliation of uncertain
external operations. A tenant-wide execute sweep is not an assignment to a
specific project; it does not pass this fence.

The remaining integration is authoritative reviewed task scope, atomic
crew/budget reservation and existing-queue enqueue on that same transaction,
plus pre-effect and recovery enforcement. This change does not call the
fence from a live worker, change the older-sprint hold, or send a nudge.
The embedded PostgreSQL check validates row predicates, not concurrent locks
or production roles. Keep the flag off until the release-bar pilot proves
the full path with an owner-gated prior PR.
