# Design: Throughput + Value, items 1 and 2 (#751)

Revision 3. Revision 3 folds in Dot's three integration points on revision 2
(comment 8171121853): repair after a PR opens, the owner action's scope and
identity, and the release and timing boundaries. Revision 1 folded in Dot's red team of the frozen drafts #755
(comment 8166566040) and #758 (comment 8166783306). This revision folds in
Dot's spec hold on #765 (comment 8171027955), the owner's direction on #751
(comments 8166475107 and 8168091774), and the PREVENT → NUDGE → EMAIL ladder
(Muse, Tasklane, Dec 28 23:44Z) with Dot's incident-counting rule (23:56Z).
Each probe becomes a fixture in tasks.md.

## T-1. Stage measurement (read-only)

### Grain and identity

A measurement row is never "one decision". The chain is:

1. **Approved plan**: the sprint decision, its approved revision and its
   tenant, project and generation, with the approval time.
2. **Order**: one concrete task of that plan (`runs.subject.task_id`), with the
   revision of the order that was approved. A legacy decision with no task is
   its own explicit category, `taskless`, and is never mixed into order counts.
3. **Attempt**: one engineer run for that order (run id, its `started_at` and
   each retry as its own event, never folded into the final state).
4. **PR**: canonical repo, PR number and the head SHAs it carried, bound to the
   attempt that opened it. A repair, a supersede or a carry-over is linked
   activity on the same order, counted as repair work, not as a new order.
5. **Merge**: the exact merge of that PR, proven by `merged_at`, the merge
   commit SHA and the PR's repo and number together. The reviewed head is a
   separate field (`DeploymentReceipt.reviewed_head_sha`) and is never used in
   place of the merge SHA. Job or run success is not merge proof.
6. **Release**: see below.

Every relation is joined on canonical tenant, project, generation and repo as
well as its own ids, so a reused PR number, another generation or another
project's record can never join. A PR shared by two orders is one PR and one
merge. It is attributed to each order it carries for timing, and it never by
itself proves either order's acceptance outcome (that is #750's contract).

### Release

An exact merge-SHA join is necessary and not enough. A stage is `released`
only with an authoritative successful deployed-build receipt for the intended
environment whose deployed commit is the merge SHA, or a descendant of it whose
ancestry was independently verified (never a claimed descendant). The existing
`DeploymentRecord.status` and `DeploymentReceipt` give the states:

- `released`: a healthy deployed build of that commit in the intended
  environment;
- `unhealthy`, `failed`, `abandoned`: the deploy did not succeed; no release
  credit, whatever `verified_at` says;
- `pending`: still checking;
- `unverified`: no receipt binds a build to this commit, the environment is
  not the intended one, or the ancestry is unproven.

The provider's deploy time is the release time. The time we observed it and
the time health was verified are kept separately and never substituted.

Release applies only to an order whose project deploys the change. An order
whose non-deployment is backed by evidence (a CLI, a library, docs, a
project with `deploy_target: none`, confirmed in its pinned evidence
contract) earns verified completion from its exact merge plus its applicable
behavioural acceptance (for an approved docs-only order, its approved docs
criteria). A deployable order earns verified delivery from the contract's
verification subset (test deploy and required QA, T-6); production release
is measured separately with the deployment proof above. A missing contract or
an unreadable deploy configuration is `unknown`, never `not_applicable`. The
read reports these separately, and `not_applicable` is never mixed with
`unknown`.

### Chronology

The chain is approval → queue → claim → preflight → PR opened → review and
CI → merge → deploy. Validity is checked on the causal edges that apply, each
within its own attempt and reviewed head, not as one rigid total order across
retries: an earlier attempt's early check, or a retry's second claim, does not
make the chain invalid. A chain that breaks a causal edge (merged before the
plan was approved, merged before the PR opened, deployed before the merge, an
attempt's PR opened before that attempt's claim) is `invalid` and left out of
every statistic. Review and CI are taken for the head that was merged: a green
check on a later moved head does not stand in for the original review.

### Receipts and time

- A stage time comes only from an authoritative source timestamp: GitHub's
  `created_at` and `merged_at` for a PR, the job table's enqueue, claim and
  finish times, the engineer run's typed attempt events, the provider's deploy
  time. A time the system merely observed (a mirror pass, a sync, "now") is
  labelled `observed_at` and is never used as an event time.
- Events are read by structured kind, status and reference. Free text is never
  parsed as authority (a failed event that mentions a URL is not "opened").
- Where no existing record proves a stage, T-1b adds typed stage receipts going
  forward (see below). Old history is not backfilled with invented times.
- An unknown end never yields an elapsed time.

### Intervals

A span is computed only inside one chain. Time is split into disjoint classes,
in this precedence where intervals overlap:

1. **owner_held**: waiting on the owner (a question, a hold, an owner action);
2. **attempt_failed**: the duration of an attempt that ended in failure, from
   its start to its failure;
3. **retry_wait**: the backoff after a failure, up to the time the next
   attempt became eligible (`eligible_at`, or the requeue's enqueue time);
4. **active**: machine work with a typed start and stop (preflight, a model
   call whose usage record gives both ends, a repair attempt);
5. **waiting**: queued or between stages on the machine side, including the
   time from eligibility or enqueue to the next claim after a backoff;
6. **pending**: not finished as of the read.

No interval is counted twice, and the classes of one chain sum to its measured
span. Where a source gives no boundary between backoff and queue (no
`eligible_at`, enqueue or claim time), that stretch is `unknown`, never split
by an invented partition. Repair work and queued work keep their own classes; a failed attempt does
not swallow them. A wall-clock span is never reported as active model or build
time.

### Missing, censored and invalid

Each stage value is one of: a measured duration, `unknown` (a source is
absent), `not_applicable` (the stage does not exist for this order, such as no
deploy for a docs change), `censored` (not finished as of the read), or
`invalid` (impossible chronology). Counts of each are reported. Missing is
never zero. Medians and p90 are computed only over the cohort where that stage
is measured, and each statistic states its cohort. Abandoned, rejected and
withdrawn orders are reported separately.

### The read

- One snapshot, with an explicit `as_of` and cutoff.
- Tenant-scoped by default. An operator-only aggregate across tenants is a
  separate, explicit command. The project filter applies to every relation.
- Output is counts and statistics with their cohort, plus per-order chains on
  request. No raw unrelated data.
- Read-only: no lock, cadence, concurrency or cap change, and no figure from it
  is used to justify a dispatch change before T-1's acceptance.

### Stage receipts table (T-1b)

`order_stage_receipts`, additive: tenant, project, generation, decision id and
approved revision, order id and revision, attempt id, repo, PR number, head SHA,
merge SHA, environment, stage kind, status, source time, observed time, source
(enum), reference, and an idempotency key. The key is the event's own identity
(kind, reference, status and source time), so a repeated observation of the
same event writes once, while a genuinely new status or a new retry is a new
receipt. Tenant RLS as every tenant table. A producer that cannot write its
receipt carries on; the stage reads `unknown`.

## T-2. Blocked, held and retryable, typed

### Order identity and the admission claim

The **order identity** is frozen before admission: canonical tenant, project,
generation, repo, decision id, approved plan revision, order id and order
revision. The disposition, its reason and the attempt id are separate fields,
never part of the identity, so learning a reason after an attempt never changes
which order it was.

Each attempt also carries an **authorized purpose**, which is not part of the
identity:

- `initial_open`: the first PR for the order;
- `repair`: one bounded repair episode on the order's exact canonical PR,
  keyed by that PR, its reviewed head and the question or ruling being
  answered, inside the approved scope (the existing #760 owner sweep and the
  changes-requested repair path).

A terminal `pr_opened` prevents a second `initial_open`. It never prevents a
legitimate repair of the same order. A repair runs only while the PR's head is
the reviewed head it was keyed to and the approval is readable, never clears
an independent hold, and earns no new order and no sprint credit.

Admission takes one **atomic active claim** on that identity: the same
claim-and-fence pattern as the K-2 refresh receipts (epoch only grows, a lease,
the current-claim check before each paid step). Only the claim holder may start
paid work for the order, on every existing paid path: execute, repair, the
corrective retry, preflight retries and provider failover. There is one
active claim per order at a time, whatever the purpose, so a repair waits for
an initial open and the reverse. A second visit for the same identity and
purpose (or the same repair episode), concurrent or after a restart, sees the
claim or the episode's terminal receipt and ends `duplicate` with no paid
call. This adds no concurrency: it is the existing tenant lock plus a per-order
fence.

### States

```
admitted ─► attempting ─► pr_opened                  (terminal for initial_open;
                     │                                   a repair episode may follow)
                     ├──► retryable ──(backoff)──► attempting
                     ├──► held_owner                 (terminal until reopened)
                     ├──► owner_action_required      (terminal until resolved)
                     ├──► machinery ──(recovered)──► admitted
                     └──► uncertain ──(reconciled)─► one of the above
```

- `pr_opened`: a PR exists for the order. It means crew-ready, not merged,
  released or a fulfilled sprint unit; those are T-1's merge and release
  stages and #750's outcome.
- `retryable`: possibly transient model output or tool failure. One output
  with no allowed changes is `retryable`, never terminal. At most **3**
  attempts per order identity (configurable, default 3), with 1-hour then
  4-hour backoff, then `held_owner` with the reason.
- `held_owner`: the owner's judgment or answer is needed. Reopened only by
  that answer or by a new approved plan or order revision (a new identity).
- `owner_action_required`: work only the owner can do, which a PR cannot (see
  below). Decided by a deterministic check of the order before any paid call,
  never from model output. Zero paid calls, zero retries.
- `machinery`: something on our side stopped it (store, provider, checkout).
  It never needs the owner. It is requeued when the machinery recovers.
- `uncertain`: a provider call or PR write may have happened but its result
  was not recorded. Before any new paid attempt, the order is reconciled
  against exact evidence: the order, attempt, PR and head together, and the
  run's recorded provider call. An open PR on a branch of the same name is not
  enough. Reconciliation never pays again. If the result stays unknowable
  after a bounded number of reconciliation reads, the order is held as
  `machinery` with an operator alert, never paid blindly, and independent work
  continues.

Every transition is a durable, idempotent receipt. A terminal receipt is
written once. An independent hold (another path's `owner_must_merge`, a
handoff) is never overwritten.

### Durable before paid, and store failures

- If the claim or the visit receipt cannot be written, no paid attempt starts
  and the visit is `machinery`. The operator is alerted once per outage where
  that alert can be stored durably; during a store outage the alert is
  best-effort and says so, never claiming exactly-once.
- If the terminal receipt, the question or the HQ action cannot be saved, the
  order stays `uncertain` and is reconciled next visit without a second
  charge. It is never reported as delivered or held on a record that does not
  exist.
- A stored hold is honored only when its identity matches the order being
  visited, after the manifest and identity are resolved. A record from another
  tenant, project, generation, repo or revision is `unverified` and reconciled.

### Jobs

- An execute job whose visits ended `held_owner`, `owner_action_required` or
  `duplicate` finishes as a recorded terminal visit with those counts. It is
  not `dead` and not counted as delivered. Completed work is never rerun, and
  independent orders and projects in the same pass still run.
- `machinery` defers the job with a reason instead of failing it.
- An `owner_action_required` order ends its **order visit** at once as a
  recorded skip with reason `owner_action_required`. The tenant job carries on
  with its other orders and reports the aggregate typed counts. A `machinery`
  stop defers only the unfinished work, never work already finished.

### Owner-only work: PREVENT → NUDGE → EMAIL

Owner direction (Sidd, Dec 28, #751): "Nudge the owner but don't send owner
regular emails for this." The ladder:

1. **NUDGE (owner action).** Owner judgment, permission and one-off chores
   become **one durable HQ action** in the owner's "Waiting on you" list,
   naming the exact items (for twin a9cfe4c5, both branch names) and the one
   action. No dead-job email, no routine email and no new recurring digest
   email for it. The action waits until the owner does it, answers it or
   dismisses it. A permission the crew lacks is one explicit, scoped ask in the
   same form.
   - The action's identity is a stable, scoped incident id (tenant, project,
     repo, order identity and action class). Run, PR, head and question are
     mutable provenance aliases on it, not its key, so a new run or a
     re-asked question on the same unresolved incident updates the one action.
     The existing `owner_action_handoff` (repair B) projects into this
     identity, keeping #760's head and withdrawal semantics. Owner action
     pending is neither fulfilled nor a failure.
   - Owner-only and permission chores never email, even where the old job
     would have been marked dead. The owner's zero-email rule takes
     precedence over any other notifier rule.
   - On resolution (done, answered, dismissed) the action's receipt closes
     once. A later genuine occurrence gets a new identity.
2. **PREVENT (a suggested platform rule).** Two **distinct** verified
   incidents of the same chore suggest a native rule that would make it
   disappear. Distinct means a different immutable work identity, keyed by
   tenant, project, repo, action class and the work's own identity (for
   example the branch name and head); a retry, restart or repeat of the same
   incident is not distinct. The suggestion is added to the **same** HQ
   action, never a new nudge, with the evidence, the setting's current state
   and scope, and the tradeoff. A repository-wide setting is the owner's to
   approve and is never changed by the crew.
   - For twin: GitHub's "Automatically delete head branches" removes future
     merged PR head branches only. It does not clean existing stale, unmerged
     or protected branches, follows the head repo for forks, and needs write
     access. It is suggested only after reading the setting and the branches;
     an unknown or already-enabled setting, or an ineligible branch, gives no
     prevention claim.
   - A suggestion counts as delivered only once the owner answers it. A
     dismissed or ignored suggestion never creates another nudge; changed
     facts supersede it in place.
3. **EMAIL (genuine failures only).** Only a genuine operational incident that
   needs the owner's decision gets an email, for example a verified release
   health failure that needs a rollback decision. Work that only the owner can
   unblock because of a protected branch, a missing permission or an
   owner-only chore is a NUDGE, not an email. The email is deduped per
   failure identity. The email reads in
   under 15 seconds: one sentence on what was attempted, why it cannot go on
   and the one action that unblocks it, the project and decision in plain
   words, and a link to HQ. Empty "unavailable" lines are dropped; the full
   diagnostics stay in HQ for operators.

### The deterministic pre-model check

Before any paid call, the order is checked against a fixed list of action
classes a PR cannot perform (deleting or renaming branches, changing
repository settings, rotating secrets, inviting people, anything outside the
repository's tree). A match is `owner_action_required`. The list only grows by
spec revision. Nothing in the list is ever done automatically.

## T-6. Release chain: delivery, verification and release

Owner refinement (Sidd, Dec 28) with Muse's structuring, and Dot's six
invariants from the qxplore partial-deploy replay (run 52426359777: plan and
test apply succeeded, the frontend build failed, the frontend and prod deploy
were skipped). This section is spec only. It changes no gate, cap, consent,
cadence, workflow or repository setting.

### Three clocks

An order passes three separate points, and each has its own clock:

1. **Merged** (engineering done): the exact merge of the order's PR (T-1).
2. **Verified delivery**: QA and DevOps proved the merged change works in the
   owner-confirmed test environment, or, for a repo that does not deploy, the
   exact merge plus the applicable behavioural evidence. No deployment is
   invented for a repo that has none.
3. **Released**: a successful, healthy production deploy of the same artifact
   (T-1 Release).

The sprint closes on schedule on what is merged and verified at its cutoff.
Unfinished verification and a waiting owner gate never hold a sprint open. The
on-time floor is frozen from the units actually verified at the cutoff.
Pending verification is honest carry-over, not a pass and not a crew failure.
A verified test delivery counts even if the owner never promotes it. A late
verification appends fulfilment to its origin sprint exactly once. It never
rewrites the origin sprint's frozen verdict and never credits the next sprint.
Every read shows all three counts.

### In QA & DevOps Check (verification)

A named stage between merged and released.

- An item enters at its merge and leaves the sprint's critical path. It waits
  in a persistent, project-scoped queue owned by the QA and DevOps seats, one
  row per release candidate (deduplicated), carrying its origin sprint,
  decision and order. Credit stays with the origin sprint.
- Overflow is a normal, visible state. The board shows, per project,
  "in verification: N, oldest: X sprints". There is no nudge while an item ages
  inside the threshold.
- QA and DevOps capacity is shared: verification work takes its own bounded
  claim and lease, oldest-ready first with project rotation, typed deferral
  and backoff, and no lock held across a provider call or an owner wait. It
  never starves engineers and changes no existing cap.
- The read exposes queued, running and held counts and the oldest age.

### The 3-sprint threshold

The threshold governs **unfinished** verification only: queued, flaky, a test
environment that is unavailable, or backlog.

- The project's effective cadence is pinned when the item is admitted. The
  threshold is three subsequent elapsed **scheduled** sprint windows, with an
  explicit due timestamp (a 1-hour project reaches it after about 3 hours, not
  after three worker sweeps or three close jobs). A restart or a cadence edit
  does not reset it. A paused or missing cadence is shown as such; no cycles
  are invented.
- At the threshold there is exactly one owner decision with named options:
  re-verify now (QA priority), keep waiting (with a reason and a new review
  date), propose a rollback, or accept and promote on the owner's explicit
  word. The threshold creates a decision, never an automatic action.
- A **failed** check does not wait. It becomes tracked work at once (one
  scoped follow-up), even when another job of the same run is green.
- Waiting for production approval is the release track, not this stage, and
  never counts toward the threshold.

### Evidence contract

What proves each stage is a versioned contract, not names that contain
"deploy" or "test".

- The collector proposes the exact workflow ids and paths, the trigger,
  default branch and path filters, environment ids, the required jobs or
  stages and their dependencies, the test procedure and required signals, and
  the expected artifact identity. The owner confirms it, and the confirmed
  version is pinned at merge. A change re-confirms only the affected stages.
- A missing, disabled, inaccessible or ambiguous contract is `unknown`, never
  not-applicable and never approved.
- Skipped by path filter, skipped after an upstream failure, cancelled,
  waiting for environment review, genuinely missing and provider unreachable
  are distinct outcomes.
- Every required stage must be for the same artifact: the merge SHA (or a
  build proven to contain it), an immutable digest, the environment and its
  configuration, with a successful deployment and real QA assertions. A
  plan-only green job, an unrelated workflow's success, a plain 200 or a
  mutable `latest` artifact proves nothing. Multiple workflows, rerun attempts,
  manual dispatches and a concurrent or superseding merge never cross-pair.
- Source and observed times are recorded separately, as in T-1.

### Bounded reconciliation

- Each stage has an expected-run window from the pinned contract (explicit,
  owner-configurable; for example 30 minutes for an automatic trigger, none
  for a manual gate). Past it, and only after a successful scoped
  enumeration, the stage gets a typed `missing` or `failed` receipt and one
  durable incident for that candidate and stage. A run that cannot be read
  (denied, inaccessible or ambiguous) is `unknown`, never `missing`.
- Reconciliation reads existing events plus a bounded backstop, deduplicated
  by project, merge, contract, stage and attempt. No noisy dead jobs.
- A real partial deploy failure is tracked work at once. A recovery appends a
  new successful attempt; the earlier failed receipt and unaffected work stay.
- Nothing here assumes permission to rerun, deploy or revert, or starts an
  unbounded paid repair loop. Waiting for a manual approval is its own clock,
  never a missing-run timeout.

### Approval scope

- The crew may approve only an owner-confirmed **test** environment, under the
  project's current authorization, for the exact workflow run and attempt,
  environment and artifact, with a fresh permission check and an idempotent,
  audited action. It never changes GitHub protection or prevent-self-review
  rules and never substitutes a token.
- Production and any ambiguous gate stay owner-only: one waiting action and
  at most one reminder per release candidate, never a repeated email.
  Approving is not a successful deployment.
- Accept-and-promote is the owner's explicit act on one exact candidate. It is
  shown as unverified or waived, earns no QA or floor credit and never
  bypasses a GitHub gate.
- Stale QA (an expired contract TTL, or a changed artifact, required
  configuration, dependency or target, or an unproven supersession) needs
  renewed verification before promotion. A plain advance of main does not
  invalidate an independently immutable tested artifact. Stale evidence is
  never promoted automatically.

### Direct-to-prod projects

A project whose approved merge is also its release authorization publishes
that in an owner-confirmed direct-prod contract, with current release-aware
merge consent (or the owner merges). Discovery never broadens historic
consent. There is no test safety net, so the full exact-head pre-merge checks
apply, and released or verified still needs post-merge production deployment
plus artifact smoke and health evidence. A failed smoke or deploy opens one
scoped fix-forward or revert proposal through the existing approvals, never an
automatic rollback. A revert receipt needs exact reversal proof, not a
proposed or merged unrelated fix.

### Amendments from Dot's review of #777

**Pause.** Cadence and boundary ids are pinned at admission. Only elapsed
eligible scheduled windows count, never worker or close visits. An explicit
owner pause suspends accrual: accrued windows and remaining time are kept,
pause and resume times are recorded, and the due time is recomputed from the
remainder without a reset. A missing or invalid cadence makes the threshold
unknown and invents no deadline. Resume uses the originally pinned cadence
even if the owner edits it; only an explicit owner-rescheduled review date,
after the one decision, changes the next review, and it never resets the
incident. An outage or backlog is not a pause: scheduled windows keep
elapsing. Failure evidence is still recorded at once during a pause, and no
paid action or new approval happens while paused.

**Verification subset versus release subset.** The evidence contract names
which stages prove verified delivery (test deploy and required QA) and which
prove production release. Verified delivery needs only the first subset; a
test success with production held earns verification credit while release
stays pending. A non-deploying order needs an evidence-backed non-deployment
finding, its exact merge and its applicable behavioural acceptance; a missing
contract or unreadable deploy configuration is `unknown`, never
not-applicable (this replaces T-1's "exact merge alone"). Late evidence after
a cutoff never changes a frozen verdict; a real rollback or regression later
appends a separate current-state correction.

**Candidate and incident identity.** A release candidate is pinned to
canonical tenant, project, generation, repo, exact merge, contract revision,
intended environment and artifact. One candidate may cover several orders,
mapped explicitly, with per-order proof and no duplicated merge or credit. A
wrong-repo PR number, a stale generation, one artifact over several merges,
or a changed contract or artifact is a new version or attempt, never a
cross-pair. A stage is `missing` only after a successful scoped enumeration
and an elapsed expected window; inaccessible, denied or ambiguous is
`unknown`. Receipts are per exact provider run, attempt, job and status. At
most one incident is active per candidate and stage; retries and recovery
append to it, and a new incident needs an authoritative resolution first.

**Test-gate fence.** Project merge consent is not authority to approve a
deployment. Approval needs a separately scoped test-gate permission for the
exact environment and action, under the current grant, contract and
generation, rechecked at the moment of approval against the current run,
attempt, artifact and pending state, with a durable idempotent claim and
receipt and no blind retry after an uncertain result. If the provider cannot
target the exact run, the gate is the owner's. An owner waiver is a
revisioned record for one exact candidate, stays unverified and is separate
from production authorization. The existing post-deploy probes are
founder-only and Vercel-shaped; T-6 reuses them only through tenant-safe,
read-only adapters, and unsupported access reads `unknown`. T-6 stays
independent of T-4/T-5 paid concurrency.

### Sequence

Spec first (this section), then read-only shadow receipts on the T-1b store
and the existing deploy verification, close and notice machinery, then the
verification queue, then the explicit test-gate action behind its own
authorization and a canary. No new scheduler and no unrelated throughput
change.

## Failure behavior

- An unreadable source is `unknown`, never zero.
- A receipt write that fails leaves the stage `unknown`; it never blocks work.
- A claim or visit store that fails stops paid work for that order and says so.
- Hard stops stay where they are: spend, tenant isolation and destructive
  actions.

## Acceptance (separate from spec green)

Acceptance measures improvement, not only the absence of dead jobs.

1. **Baseline.** On one disposable repo, T-1 reads one sprint before T-2: queue
   wait, active time, retry wait, owner-held time, rework, owner touches,
   spend per verified unit (from the authoritative cost ledger) and exact
   merged and released outcomes, with every unknown counted.
2. **Comparison.** The measure is **verified delivery**, judged by the same
   frozen evidence contract and criteria on the baseline and on the new
   sprints: evidence-backed non-deployment plus exact merge plus applicable
   acceptance for a non-deploying order, and the contract's verification
   subset for a deployable one. Merged, QA-verified and released are each
   reported separately, with their unknowns; production promotions and PR
   counts are not the measure, and no definition changes between cohorts.
   Two consecutive new sprints after T-2, on the same repo with comparable
   window, capacity, owner authorization and risk, run with no manual
   recovery. They pass only with higher verified delivery than the baseline,
   no dead execute job for held or owner-only work, and no repeated owner
   email for one item. Without a comparable baseline the result is reported
   as unverified, not as a pass.
3. **Twin.** The twin a9cfe4c5 case produces zero emails, one HQ action listing
   both branches, zero paid calls and zero retries, while unrelated approved
   orders continue.

T-3 to T-5 are judged against this measured evidence. No cadence, cost or
concurrency is raised to manufacture a pass.
