# Tasks: Throughput + Value (#751)

No implementation starts until this spec has the recorded 3-way green flag
(Claude ready, Dot no open probes, Muse verified). One PR per task, based on
`main`, titles start with `throughput <n>:`. Each PR is held for Dot's probes
on its current head and Muse's verification. Consent, caps, cadence, crons,
merge gates, the advisory lock, concurrency and settings stay as they are.

Draft PRs #755 and #758 were opened before this gate. They are frozen and will
be rebuilt against this revision.

- [ ] **0. Spec.** This change.
- [ ] **1. Stage read (T-1a).** Read-only: grain and identity, authoritative
  times only, structured events, exact merge and release joins, disjoint
  intervals, unknown/censored/not applicable/invalid counted, cohort-scoped
  statistics, one snapshot, tenant-scoped by default. CLI read only. Low risk.
- [ ] **2. Stage receipts (T-1b).** The additive `order_stage_receipts` table
  (new migration) and idempotent writes from the producers that already know
  each fact. No backfill. Low risk.
- [ ] **3. Order identity, claim and typed states (T-2).** The frozen order
  identity with an authorized purpose per attempt (initial open or a bounded
  repair episode); one atomic active claim across execute, repair, corrective,
  preflight and failover paid paths; durable idempotent state receipts; the
  deterministic pre-model check; bounded retries (3 by default, 1h then 4h);
  `uncertain` reconciliation without a second charge; scoped hold matching;
  job outcomes that are neither dead nor delivered for held work. No change to
  consent, budget checks, the lock or cadence. Medium risk.
- [ ] **4. Owner action, prevention and email (T-2).** PREVENT → NUDGE →
  EMAIL: owner-only work as one durable HQ action, with `owner_action_handoff`
  projected into the same identity; distinct-incident counting and one
  suggested native rule on that action; genuine-failure email, deduped, under
  15 seconds to read. No repository setting is changed by the crew. Medium
  risk.
- [ ] **5. T-3.** Close-visit dedupe and eager refill. Own spec revision first.
- [ ] **6. T-4 and T-5.** Dispatch through the claim seam with budget holds,
  then the 2-in-flight canary. Sidd's yes before implementation.
- [ ] **6b. T-6 release chain.** Spec section T-6 (this amendment) first,
  then, one PR each: read-only shadow receipts for the three clocks and the
  evidence contract; the verification queue with the pinned-cadence
  3-sprint threshold and its single owner decision; the test-gate approval
  action behind its own authorization and a canary. No deploy, rerun, revert,
  gate or setting change from the crew. Medium risk; the approval action is
  high risk and needs Sidd's yes.
- [ ] **7. Acceptance.** As in design.md: a T-1 baseline, then two
  consecutive comparable sprints with higher verified completion, and the twin
  case.

## Negative fixtures every implementation PR keeps green

From Dot on #758 (T-1):

- a PR A that never merges and a sibling PR B that does: B's review time is
  B's own;
- two decisions sharing one PR count one PR and one merge;
- a failed event that mentions a URL is not "opened";
- a missing failure time is `unknown`, not 0;
- merged before opened is `invalid`;
- a mirror pass over a historical merged record does not create an event at
  today's time;
- an unmerged sibling's deploy, or a deploy on another repo with the same PR
  number, never joins;
- a run joined only by decision id, or a merge or deploy row outside the
  project filter, never joins.

From Dot on #755 (T-2):

- one empty model output is `retryable`, and after the owner answers and the
  plan is corrected the order is attempted again;
- a run-store save failure stops the second paid attempt and alerts once;
- a question-store failure after the run is saved reconciles the question on
  the next visit without paying the engineer again;
- a stored run with the same decision id but another tenant, project or repo
  does not hold this order;
- a held-only execute pass is neither `dead` nor delivered, and an independent
  order in the same pass still runs.

From Dot on #765 (release and chronology, T-1):

- a failed, unhealthy or abandoned deploy of the merge SHA with a
  `verified_at` gets no release credit;
- a healthy deploy in the wrong environment, or of a claimed but unverified
  descendant, is `unverified`;
- a deploy that names the reviewed head instead of a squash merge's commit
  does not join;
- merged before approval is `invalid`; a green check on a later moved head
  does not stand in for the original review;
- the same deploy event observed twice writes one receipt, and a new status
  writes a second;
- a 10-minute failed attempt followed by a 1-hour backoff is 10 minutes
  `attempt_failed` and 1 hour `retry_wait`;
- a PR shared by two orders proves neither order's acceptance outcome.

From Dot on #765 (identity and claim, T-2):

- two concurrent visits, or a visit and its restart, for one order call the
  fake provider exactly once; the other ends `duplicate`;
- a stale claim after its lease is recovered, and an ambiguous PR write is
  reconciled to the existing PR with no new paid attempt;
- a new approved order revision is a new identity; a claim from another
  generation does not hold;
- the fourth attempt never starts: after 3 retryable attempts the order is
  `held_owner`;
- a provider outage is `machinery`, files no owner question and is requeued;
- a mixed pass (one PR opened, one held, one machinery) records each, is not
  dead, and a rerun does not repeat the opened PR;
- a failed save of the terminal receipt or question leaves `uncertain`, never
  delivered or held.

From Dot on #765 and the owner on #751 (owner action):

- twin a9cfe4c5, swept and restarted: zero paid calls, zero retries, zero
  emails, one HQ action naming both branches, unrelated orders still run;
- repair B's owner-only handoff revisited is the same single HQ action;
- two distinct merged crew branches in two sprints with the setting read as
  off add one suggestion; the same incident retried adds none;
- an unknown or already-enabled setting, a protected branch or a fork branch
  gives no prevention claim;
- a dismissed suggestion creates no new nudge; resolution closes the receipt
  once and a later real occurrence gets a new identity;
- a genuine failure sends one email that leads with the action and sends no
  second email for the same failure identity.

From Dot on #765 revision 2 (comment 8171121853):

- changes requested on an opened PR runs one repair episode under the
  order's claim and never a second initial open; the same episode twice calls
  the provider once; a moved head or an unreadable approval stops the repair;
  an independent owner-merge hold is not cleared and earns no sprint credit;
- an uncertain visit does not take an open PR on a same-named branch for
  another attempt or head as its own; an unknowable result holds as
  `machinery` with one operator alert, no new paid attempt, other orders run;
- a twin owner-only order ends its order visit, and the same tenant job still
  runs an unrelated order and reports both counts;
- repair B's handoff revisited with a new run and a re-asked question stays
  one HQ action; a recurrence after resolution is a new action;
- a protected branch or a missing permission is one HQ action and no email;
  the email fixture is a verified release health failure needing a rollback
  decision;
- a library or docs order whose non-deployment is backed by its pinned
  evidence contract is a verified completion from its exact merge plus its
  applicable acceptance, reported apart; an unreadable deploy configuration
  is `unknown` and earns nothing from the merge alone;
- a test-verified order with production held indefinitely earns verified
  delivery while its release stays pending;
- a direct-to-prod merge whose smoke check fails earns no release or
  verification credit and opens one fix-forward or revert proposal;
- an owner pause after two windows suspends the threshold, and on resume one
  window remains; a scheduler outage still counts its windows; no duplicate
  notice;
- a required stage whose run cannot be read (denied or ambiguous) is
  `unknown`, never `missing` after a timeout;
- a retry with its own later claim keeps the chain valid;
- an hour of backoff then 20 minutes in the queue is 1 hour `retry_wait` and
  20 minutes `waiting`; with no eligible or enqueue time the stretch is
  `unknown`.

From Dot on #751 (T-6 release chain, comment 8173570651):

- qxplore's exact partial failure gives a failed test-stage receipt, the prior
  successful plan unchanged, one follow-up, prod `skipped` (not waiting on a
  gate), no delivered or production credit, and the next sprint starts;
- a rerun success for the same artifact is QA-verified; the prod gate is held
  indefinitely with one owner nudge, no self-promotion and no change to the
  frozen sprint;
- a wrong SHA, another project or the same PR number in another repo never
  joins;
- an out-of-order duplicate event writes once; a rerun or superseded artifact
  never cross-pairs;
- a denied grant is not an approval; a skipped required job is not a pass;
- a direct-prod merge with a failed deploy opens one fix-forward or revert
  proposal and earns no release credit;
- an item unverified for three scheduled windows on a 1-hour and on a weekly
  project produces exactly one owner decision and no automatic action, and a
  recovery after it is appended once to the origin sprint.
