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
whose release is explicitly `not_applicable` (a CLI, a library, docs, a
project with `deploy_target: none`) earns verified completion from its exact
merge alone. An order that requires release needs the deployment proof above.
The read reports both kinds separately, and `not_applicable` is never mixed
with `unknown`.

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
2. **Comparison.** Verified completion is an exact merge for an order whose
   release is `not_applicable`, and a verified release for an order that
   requires one; both are reported separately. Two consecutive new sprints after T-2, on the same repo with
   comparable window, capacity, owner authorization and risk, run with no
   manual recovery. They pass only with higher meaningful completion than the
   baseline (verified merged and released orders, not PR count), no dead
   execute job for held or owner-only work, and no repeated owner email for one
   item. Without a comparable baseline the result is reported as unverified,
   not as a pass.
3. **Twin.** The twin a9cfe4c5 case produces zero emails, one HQ action listing
   both branches, zero paid calls and zero retries, while unrelated approved
   orders continue.

T-3 to T-5 are judged against this measured evidence. No cadence, cost or
concurrency is raised to manufacture a pass.
