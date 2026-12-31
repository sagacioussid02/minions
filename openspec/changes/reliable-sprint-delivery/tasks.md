# Tasks and release evidence

## R0. Spec review only

- [ ] Resolve the four approval questions in design.md and agree on authority and rollout ownership.
- [ ] Extend the joint PR 1/PR 4/PR 5 inventory once; approve PR 5’s shared transition map, stable keys, redaction and reconciliation invariants before rollout.
- [ ] Record beta fixture, exact timer thresholds, preflight no-spend/dry-run baseline and how the operator will obtain the GitHub, queue, decision and ledger receipts; no canonical migration, live pilot or rollout before review; flag-off behavioral stage proofs may proceed.

## R1. Introduce the contract in observe mode

- [ ] Model immutable plan revisions, sprint/window identity and progress receipts; stage idempotent transitions and conflict detection using synthetic projects.
- [ ] Prove both legacy and new readers use identified records and log divergences without enqueueing or sending anything.
- [ ] Test two tenant scopes with the same project name and overlapping jobs, concurrency at window boundary, and reconciliation of unknown external effects.

## R2. Fix the first-plan behavior (#543)

- [ ] Separate evidence sufficiency from the presence of a brief; use typed waiting/read failure/scheduled states with evidence receipts.
- [ ] Bind saved guidance version to a durable idempotent enqueue/promotion, preserving active lease and retry semantics.
- [ ] Verify minimal usable repo, truly empty repo, unreadable repo, blank optional guidance, pending dossier, multiple concurrent saves, and failure after save but before queue materialization.

## R3. Implement rolling sprint continuity (#548)

- [ ] Change scheduler and worker together behind a shared, initially disabled pilot policy; verify explicit cadence windows, stable opportunity key and conflict/capacity signals.
- [ ] Preserve #229 occupied-work protections and existing launch, approval, budget and PR limits; no overlapping claim, no auto-approval and no accidental promotion of older work.
- [ ] Verify an owner-blocked old PR, free and exhausted capacity, a dependency conflict, late approval and missed ticks, scheduler plus worker restart, closure without merge and uncertain GitHub response.
- [ ] Add actionable owner reminders separately with durable dedup, quiet hours/backoff and ambiguous-send recovery; dry-run by default.

## R4. Evidence-backed sprint report

Inbox/persisted integration depends on PR 5 tasks 1, 2, 4 and 5; pure evaluator tests do not require those stores.

- [ ] Freeze checklist/evidence definitions at plan approval and read actual review, checks, acceptance, risk, cost and timing sources with a fixed cutoff.
- [ ] Record one report and late addenda, with explicit unknowns; test tiny validated change, late merge, closed-unmerged PR, double-category work, missing security coverage, and late/duplicate/missing cost data.
- [ ] Reuse existing sprint audit data as evidence without two independent closure writers; validate reports and the next plan's linked learning experiment.

## R5. Pilot gate before UI

Live pilot is gated on the One Source of Truth Phase 5 release bar and a separately scoped activation approval.

- [ ] Rehearse on isolated/synthetic data, then run a fresh authorized disposable tenant through three consecutive short sprints. Use a meaningful scoped improvement in each sprint; retain approvals and existing spend cap.
- [ ] Hold a Sprint 1 PR at an owner gate across Sprint 2, restart scheduler and worker, and verify Sprint 2 drafts and independently approved work dispatches within the recorded thresholds; resolve the old PR later and verify scoped carryover and no duplicate work.
- [ ] For each sprint record project/window, plan revision, control-plane job IDs/attempts, owner/crew evidence, reviewed merge at exact head, behavior acceptance, security coverage, ledger reconciliation and all KPI verdicts; distinguish reviewed merge from draft/activity and cap verification from display.
- [ ] Validate worker/scheduler build IDs, safety gates and restart behavior, tenant scoping, Python/web regression, and current-base CI. Prove manually nudging a stalled plan was not needed; a required approval is not a manual kick.
- [ ] Rollback requires disabling new dispatch, draining and reconciling claims, preserving reports and honoring the canonical-store cutoff process; no return to silent production fallback.
- [ ] Only then spec the UI projection separately. Production data cutover and paid beta stay blocked on independent #166 spend/cap verification and migration sign-off.
