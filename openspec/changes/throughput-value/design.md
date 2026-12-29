# Design: Throughput + Value, items 1 and 2 (#751)

Revision 1. Folds in Dot's red team of the frozen drafts #755 (comment
8166566040) and #758 (comment 8166783306). Each probe there becomes a negative
fixture here (see tasks.md).

## T-1. Stage measurement (read-only)

### Grain and identity

A measurement row is never "one decision". The chain is:

1. **Approved plan**: the sprint decision, its approved revision and its
   tenant, project and generation.
2. **Order**: one concrete task of that plan (`runs.subject.task_id`), with the
   revision of the order that was approved. A legacy decision with no task is
   its own explicit category, `taskless`, and is never mixed into order counts.
3. **Attempt**: one engineer run for that order (run id, its `started_at` and
   each retry as its own event, never folded into the final state).
4. **PR**: canonical repo, PR number and the head SHAs it carried, bound to the
   attempt that opened it. A repair, a supersede or a carry-over is a linked
   activity on the same order, counted as repair work and not as a new order.
5. **Merge**: the exact merge of that PR, proven by `merged_at`, the merge
   commit SHA and the PR's repo and number together. Job or run success is not
   merge proof.
6. **Release**: a deploy or release record joined to the exact merge commit
   SHA (or a descendant the deploy record names), never by PR number or by
   project alone.

Every relation is joined on canonical tenant, project and repo as well as its
own ids, so a reused PR number, another generation or another project's record
can never join. Two decisions that share one PR are one PR and one merged
outcome, attributed to each order they carry, never two merges.

### Receipts and time

- A stage time comes only from an authoritative source timestamp: GitHub's
  `created_at` and `merged_at` for a PR, the job table's enqueue, claim and
  finish times, the engineer run's typed attempt events, the deploy record's
  own time. A time the system merely observed (a mirror pass, a sync, "now")
  is labelled `observed_at` and is never used as an event time.
- Events are read by structured kind, status and reference. Free text is never
  parsed as authority (a failed event that mentions a URL is not "opened").
- Where no existing record proves a stage, T-1b adds typed **stage receipts**
  going forward, in one new table (see below), written by the producers that
  already know the fact: claimed, preflight started and finished, PR opened
  (with GitHub's time), review state changes, owner hold started and ended,
  provider retry. Old history is not backfilled with invented times.

### Intervals

A span is computed only inside one chain (same order, attempt and PR). Time is
split into disjoint classes, in this precedence where intervals overlap:

1. **owner_held**: waiting on the owner (a question, a hold, an owner-only
   handoff);
2. **failed**: from a failure to the next attempt;
3. **active**: machine work with a typed start and stop (preflight, the
   engineer's model call where its usage record gives both ends);
4. **waiting**: queued or between stages, on the machine side;
5. **pending**: not finished as of the read.

No interval is counted twice. A wall-clock span is never reported as active
model or build time.

### Missing, censored and invalid

Each stage value is one of: a measured duration, `unknown` (a source is
absent), `not_applicable` (the stage does not exist for this order, such as no
deploy for a docs change), `censored` (not finished as of the read), or
`invalid` (impossible chronology, such as merged before opened). Counts of each
are reported. Missing is never zero. Medians and p90 are computed only over
the cohort where that stage is measured, and each statistic states its cohort
size; abandoned, rejected and withdrawn orders are reported separately so the
survivors are not read as the whole.

### The read

- One snapshot, with an explicit `as_of` and cutoff.
- Tenant-scoped by default. An operator-only aggregate across tenants is a
  separate, explicit command. The project filter applies to every relation.
- Output is counts and statistics with their cohort, plus per-order chains on
  request. No raw unrelated data.
- Read-only: no lock, cadence, concurrency or cap change, and no figure from it
  is used to justify a dispatch change before T-1's acceptance.

### Stage receipts table (T-1b)

`order_stage_receipts`, additive: tenant, project, generation, decision id,
order id and revision, attempt id, repo, PR number, head SHA, stage kind,
status, source time, observed time, source (enum), reference, and an
idempotency key (unique), so a retried producer writes the same receipt once.
Tenant RLS as every tenant table. A producer that cannot write its receipt
carries on; the stage reads `unknown`.

## T-2. Blocked, held and retryable, typed

### Dispositions

Every engineer visit for an order ends in exactly one typed disposition,
recorded on a durable visit receipt bound to an immutable **causal
fingerprint**: tenant, project, repo, decision id, approved revision, order id
and order revision, plus the reason class.

- `delivered`: a PR exists for the order.
- `held_owner`: the order needs the owner (an answer, a permission, an
  owner-only action). Unblocked only by that owner action or a replan.
- `unsupported`: the order is not code the engineer can turn into a PR (for
  example a branch deletion). This is decided by a deterministic check of the
  order *before* any paid model call, never inferred from model output. The
  order goes to the owner as an action, or is split into a valid PR task under
  the existing approval rules. Nothing destructive is done automatically.
- `machinery`: something on our side stopped it (store, provider, checkout).
  It is requeued automatically when the machinery recovers, not retried in a
  tight loop.
- `retryable`: possibly transient model output or tool failure (for example no
  allowed files in one output). At most N attempts per fingerprint with
  backoff, then `held_owner` with the reason.
- `duplicate`: another visit already holds or delivered this fingerprint.

`no_allowed_changes` from one model output is `retryable`, never `unsupported`.

### Durable before paid

- The visit receipt is written before a paid attempt. If it cannot be written,
  no paid attempt starts, the visit is `machinery`, and the operator is told
  once with the reason. A store outage never silently drops the dedupe.
- A stored hold is honored only when its fingerprint matches the order being
  visited, after the manifest and identity are resolved. A record from another
  tenant, project, repo or revision is `unverified`, reconciled, and never
  treated as this order's hold.
- If the run is recorded but the owner question or notice could not be, the
  question is reconciled on its own on the next visit, without paying the
  engineer again, and the visit reads `held_owner (notice pending)` until the
  notice exists. One question per fingerprint, across restarts.

### Jobs

- An execute job whose visits all ended `held_owner`, `unsupported` or
  `duplicate` finishes as a recorded terminal visit with those counts. It is
  not `dead`, and it is not counted as delivered. Independent orders and
  projects in the same pass are not blocked by it.
- `machinery` defers the job with a reason instead of failing it.
- Preflight retries are bounded and typed the same way: an indefinite retry of
  a non-transient failure becomes `held_owner` with the reason.

### Owner notice (email format)

One notice per hold fingerprint, and never repeated for the same one:

- **What to do**: the one action, in a line;
- **Why**: the cause, in a sentence;
- **What it unblocks**: the order and its sprint;
- a link to the order in HQ.

No diagnostic dump. The technical detail stays on the visit receipt for
operators.

### Owner-only handoffs (`owner_action_handoff`)

An owner-only handoff (from the repair B recovery path) becomes one durable HQ
action, keyed by run, PR, head and question. It shows in HQ until it is cleared
(the head moves, the owner acts, or it is resolved). It gets at most one
notice, in the format above, plus its line in the existing digest. It never
causes repeated email.

## Failure behavior

- An unreadable source is `unknown`, never zero.
- A receipt write that fails leaves the stage `unknown`; it never blocks work.
- A visit store that fails stops paid work for that order and says so once.
- Hard stops stay where they are: spend, tenant isolation and destructive
  actions.

## Acceptance (separate from spec green)

On one disposable repo: stage wait, active time, rework, spend per verified
unit and owner touches are read for one sprint, with every unknown counted.
Then two consecutive sprints run with no manual recovery, no dead execute job
for a held or unsupported order, and no repeated owner email for one hold.
T-3 to T-5 are judged against that baseline.
