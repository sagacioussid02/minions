# Design

## D1. One owner for each fact

Use one canonical tenant Postgres write path for sprint records; no production JSON fallback or second writer for these records. Bind a sprint to tenant, stable project ID and scheduled UTC window (captured cadence/time zone); allocate its sequence once in a transaction. Bind each approved plan to an immutable revision and each item to a stable work ID and original sprint. No lifecycle derivation from MAX(sprint number), job success alone, open PR count, or a prose summary.

Sprint lifecycle owns window, revisions, capacity reservations, carryover and reports. Queue owns attempts/leases and execution outcomes. Decisions own exactly what revision, risk and scope was approved. GitHub owns review/check/merge facts at the exact PR/head. The canonical cost ledger owns money; raw usage without verified attribution isn't sprint spend. Read contracts include source IDs, observed time and stale/unknown status; HQ never upgrades an inference to a fact.

Before an implementation PR, inventory every scheduler/worker dispatch and audit entry point and name the actual table/transition owner for each. Reuse a store only if it can enforce the uniqueness, replay and isolation invariants below; the legacy sprint counter is not lifecycle authority. Add a linkable receipt or outbox within the same transaction as a state transition where a follow-up enqueue cannot be atomic. During migration, follow the separate source-of-truth cutover gate; do not switch readers or writers based on matching counts alone.

## D2. Timebox closure is not cancellation

At a boundary, record the planned cutoff and available independent capacity. Seal one as-of sprint report and open exactly one next planning opportunity, whether the last sprint met the bar, missed, or has old PRs waiting. Queue idempotency keys bind tenant/project/window and operation; duplicate ticks or restarts read or repair the same receipt. Never base the next due time on when an earlier PR merges or when a report finishes. If several boundaries were missed, preserve missed-window receipts; choose the current eligible window rather than dispatch a burst of obsolete drafts. Capture scheduling thresholds per pilot before testing.

Only one new unresolved proposal is allowed per project. If an unapproved proposal is still pending at a boundary, report that exact decision and the missed opportunity; do not duplicate or approve it. The no-freeze rule addresses older *executing or blocked* work, not silence on the next plan itself. An authorized pause, unverified capacity/budget, or system-wide repository block prevents unsafe execution, not truthful reporting. No earlier approval authorizes the next sprint.

Older nonterminal work keeps its original owner, identity, decision and reservation until reconciled; a late merge is linked to that item and appears in a dated addendum, never retroactively counted as on-time. Carryover transfers only with an explicit handoff after the old claim is relinquished or proven terminal; in the meantime, it is a visible reference, not a new task. Sprint 2 may start independently with free capacity even when Sprint 1 still has an owner-gated PR. Do not force overlap when all capacity or budget is held.

## D3. Detect conflicts at plan time and again at claim time

Use canonical issue/work references, explicit dependencies, repository and component/file scope plus reservations to exclude overlapping work; model suggestions are not a concurrency lock. If write scope is unknown, use a conservative shared scope until it is bounded; no conflicting claim can proceed based on optimistic guesses. Recheck dependencies, approvals, PR capacity, budget and current tenant membership before dispatch; owner-required infrastructure changes have a separate decision for the exact scope. An empty safe scope is a visible blocked outcome, not a filler sprint.

Hold and renew reservations with a lease/fencing generation; stale workers must not initiate new external writes. Persist intent before an external write; on uncertain completion, reconcile against a stable operation ID and GitHub before retrying. If the action can't be verified, stop that item for review, don't treat an expired lease as proof nothing happened, and let independent work continue. When reservation capacity is full, show what occupies it. Keep launch-mode caps and constraints unless separately changed; prove both launch and normal cadence paths.

## D4. First-plan recovery (#543)

A finished dossier analysis is evidence, not an approval. The planner checks repo purpose, actual stack/build evidence and grounded candidate work even on a small repo; classify evidence as stated, observed or inferred. Draft only items grounded in a repo artifact, a validated backlog reference or accepted owner intent. A real unresolved goal that prevents meaningful safe work yields one precise owner question; an unreadable repo is a separate blocker and cannot be called empty. When other independent work is grounded, asking that question need not block the entire draft.

A valid answer or saved brief records an input version and a durable resume intent. Scheduler reconciliation promotes one still-unclaimed first-plan slot or enqueues it once if none exists; do not overwrite a running claim, earlier retry or backoff deadline. If work is already running, its next safe read observes the new version or a reconcile receipt requests one follow-up only if still undrafted. Save responses must distinguish saved data from a verified queue action. For beta, target the next healthy scheduler tick for an eligible input, except a recorded lease or backoff. The unanswered dossier still controls only its own merge.

## D5. Contract and KPI receipts

Before execution approve the goal, baseline, acceptance method, target, cutoff, scoped items, dependencies and evidence sources with the exact plan revision. Keep adjustments versioned and require renewed approval for changes to approved scope/risk; do not move a target afterward to make a miss disappear. One counted item gets one primary category; link supporting work without double-counting. The baseline completion checklist is 1–2 features, 2–3 bugs, 1 DevOps fix, optional warranted infrastructure with prior scope approval, and 1 docs PR. Call out any justified absence or capacity-driven change during planning; it is not permission to invent trivial changes. Require coverage and triage of all known high/critical dependency findings and verified remediation to pass security. If Dependabot is absent, use authorized defensive dependency/configuration checks, recording coverage, findings and unknowns. Do not create exploitation tasks; unresolved high/critical findings are not green, including owner-accepted deferrals.

| KPI | Baseline, measurement and evidence | Verdict rule |
| --- | --- | --- |
| Outcome | One user or operational measure; baseline and repeatable acceptance method at approval, same method at cutoff | Meets agreed target with linked evidence; missed if measured short, unverified if missing |
| Delivery | Unique committed items with reviewed, accepted merged changes by cutoff / unique committed items; show excluded and carried work separately | Meets agreed ratio and sprint checklist (or approved exception), with at least one independently reviewed useful merge |
| Quality | All shipped items have exact-head independent review, required checks and behavior acceptance; count rollbacks/reopens over an agreed follow-up window | Missing evidence is unverified, failing evidence is missed; label follow-up pending until complete |
| Continuity | Due and actual draft/dispatch timestamps, time blocked per actor, next-plan count and manual restart count from queue and decision receipts | One next draft by the agreed threshold when eligible, no manual kick or duplicate; report waiting approval separately from dispatch delay |
| Cost/reliability | Fixed cutoff, effective cap version, finalized/estimated charges separately, retries and duplicate external effects, provider/run attribution | No duplicate effects; actual cost within approved cap; incomplete attribution remains unverified and #166 is an independent release gate |
| Learning | One linked failure/lesson and one change to a test/checklist/working agreement; next sprint links its use and recurrence check | A note alone is not met; future check is unverified until applied and checked |

Lead records met / missed / unverified with input revision, evidence IDs, as-of cutoff and reason for every KPI. A completion checklist is reported separately from KPI verdicts; no average or title/diff-size proxy can hide a missed gate. Preserve the existing sprint audit as a useful signal, not an alternate source of sprint completion: capture one authoritative cutoff, seed compatible legacy audit data against the same sprint, and supersede next-plan-approval-as-close plus line-count-only meaningfulness on the new path. Tiny changes can be meaningful if their independently checked acceptance proves the outcome. Results arriving after cutoff stay date-stamped, not rewritten into the original judgment.

## D6. Owner attention

Persist who can unblock a specific item, the exact action, its link and why it matters; crew/CI wait, GitHub outage, stale metadata and cap holds are not automatically owner approval requests. Deduplicate notifications by scoped decision/action revision across restarts. Proposed pilot policy: show immediately in HQ; at most two outbound reminders (after 4h, then 8h more), honor configured quiet hours/channel, revalidate before sending, and stop on resolution, supersession or escalation. No implicit approval after reminders expire. Record sent/suppressed/escalated receipts. Reports explain remaining capacity and when independent work continues.

## Approval questions before implementation

1. Confirm pilot cadence, acceptable healthy-tick latency, and threshold for a missed or repeatedly deferred planning opportunity.
2. Confirm bounded owner reminder timing/quiet hours; only already authorized channels may send.
3. Confirm default delivery target and post-ship quality window (proposal: targets frozen per sprint; one reviewed useful merge minimum; 48-hour quality follow-up).
4. Approve the concrete storage/transition map and reader/writer handoff before data or rollout PRs.

## Review decisions and integration gates (#550)

These decisions supersede any ambiguous wording above:

- **One architecture, one writer.** This change owns behavior and evidence contracts, not a second lifecycle repository. Use the PR 1 receipts and PR 4 execution-path inventory in [docs/execution-path-inventory.md](../../../docs/execution-path-inventory.md) as the shared inventory. PR 5 task 2 is the sole sprint tuple, lifecycle and transition map owner; task 4 is the sole approval-time revision mechanism. Use #549's GitHub operation recovery, rather than creating an additional reconciliation writer. Unmapped mutation paths remain not eligible for rollout.
- **Timing.** Preserve the repository's launch cadence and normal manifest cadence by default. For R0 review, propose existing launch gaps of 24h after Sprint 1 and 48h after Sprint 2, with the next boundary anchored to the scheduled window, not the previous PR's merge or a late approval. An eligible draft is late after two configured healthy scheduler ticks past its boundary (R0 must record the actual interval and event/queue timestamps); allow compressed fake-clock timelines only in isolated tests, not as proof of the live SLO. A pending owner approval is reported separately from a missed eligible draft.
- **Reminders.** Email is the proposed outbound channel, in the owner's configured timezone for quiet hours. If timezone/channel is missing or delivery is unverified, suppress outbound and keep HQ actionable. Start in dry-run and verify delivery to a consented test recipient before any pilot send (#312 is open); preserve bounded backoff and stop rules.
- **KPI and composition.** Use the listed composition as a project-calibrated pilot default recorded at planning time, not universal quotas or filler. The lead records the Delivery KPI as missed, not an invalid lifecycle, when a fully observed sprint has zero useful reviewed merges. Review means independent approval of the exact final PR head. Apply the 48-hour quality follow-up separately and keep the deadline-based verdict immutable.
- **Sequencing.** The implementation may be reviewed as one PR with disabled pilot code and components tested in isolation; this does not authorize activation. R2 and R3 can build/stage in parallel with PR 5. R4's integration with actual persisted facts waits for PR 5 tasks 1, 2, 4 and 5. R5 live test and rollout require the One Source of Truth Phase 5 release bar, owner-reviewed shared transition map, and independently verified spend/cap behavior (#166).

### Shared map review checklist

Use these as links into the shared inventory, not a parallel catalog or a second writer:

| Fact or operation | Current entry points to reconcile | Required handoff, no new writer here |
| --- | --- | --- |
| Cadence and first-draft opportunity | `scheduled/scheduler.py`, `scheduled/worker.py`, `jobs`, current launch and normal cadence | PR 5 task 2 supplies canonical window, transition identity, and lifecycle fence; reconcile pending/running/terminal attempts |
| Plan revisions, approvals, and task dispatch | `decisions`, `tasks`, `scheduled/weekly_planning.py`, `execute_approved` | PR 5 task 4 exact approved revision; same revision and scoped work reservation required before every claim |
| GitHub side effects | `github/reconcile.py`, engineer run and review/merge flows | Reuse PR 4 intent/reconciliation; never infer that lease expiration proves no write occurred |
| Sprint close, carryover and KPI input | `sprint_audits`, existing launch close, tasks, GitHub | One PR 5 cutoff per sprint; old audit and new evaluator must not independently finalize the same mode |
| Spend/caps | `cost_log`, budget guards and existing PR 5 ledger work | Read owner-approved ledger definitions and cap version; otherwise unverified, no automatic authorization |
