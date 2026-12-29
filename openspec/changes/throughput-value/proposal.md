# Proposal: Throughput + Value, honest measurement first (#751)

## Why

Owner direction (Sidd, Dec 28): quality AND more throughput. The limiters we
observed on Dec 28 are scoped observations, not measured time:

- execute is serialized per tenant: one advisory lock, held over model work;
- `pick_tasks` returns one task per decision into a synchronous loop;
- hourly handoffs can leave a 1-hour sprint idle;
- 27 of 75 execute jobs died in 3 days, many of them blocked runs retried as
  failures; one founder decision (twin a9cfe4c5) died repeatedly and held the
  founder execute queue;
- 3,525 `sprint_close` jobs ran against 75 execute jobs in 3 days (the dedupe
  is suspect).

Two drafts went out before this spec (#755, #758). Dot's red team on both
(comments 8166566040 and 8166783306) found that neither is safe to steer by
yet: stage times were taken from observation clocks, one decision was counted
as one order, deploys were joined by PR number, a blocked engineer run was
made permanent from one empty model output, and a store failure silently
removed the dedupe. Both drafts stay frozen and will be rebuilt against this
revision.

## What changes

This change specifies only #751 items 1 and 2 (revision 2, after Dot's
spec hold on #765, comment 8171027955), which may run alongside the
company-knowledge work. Items 3 to 5 are named, and each needs its own gate.

1. **T-1 Stage measurement (read-only).** One honest read of how long an
   approved order takes to become a merged and released change, at the right
   grain (plan, order, attempt, PR, merge, release), from authoritative
   receipts only. Unknown, censored, not applicable and invalid are kept
   distinct and counted; nothing missing is read as zero. Additive typed stage
   receipts from now on fill the stages no existing record proves.
2. **T-2 Blocked, held and retryable, typed.** Each order gets one frozen
   identity and one atomic active claim before any paid work, on every
   existing paid path. A visit ends in a typed state (PR opened, retryable,
   held for the owner, owner action required, machinery, uncertain,
   duplicate) on a durable, idempotent receipt; it is never a dead job and
   never a silent success. Retries are bounded. An uncertain provider call or
   PR write is reconciled before any new paid attempt, never paid twice.
3. **Owner-only work: PREVENT → NUDGE → EMAIL.** Owner direction (Sidd,
   Dec 28, #751): "Nudge the owner but don't send owner regular emails for
   this." Owner-only work, such as the twin a9cfe4c5 branch cleanup, ends as a
   recorded skip `owner_action_required` with zero paid calls and zero
   retries, and becomes one durable HQ "Waiting on you" action naming the
   exact items. Two distinct real incidents of the same chore add one
   suggested native rule to that same action, for the owner to approve. Only
   genuine failures are emailed, once, in a form that reads in under 15
   seconds.

## What does not change

Consent, caps, cadence, crons, merge gates, the advisory lock, concurrency,
enrollment and settings stay as they are. No dispatch change is justified from
T-1 figures until T-1 itself has passed its acceptance. No migration alters or
drops an existing table: new tables only, applied by `minions db migrate`.

## Later, each with its own gate

- **T-3** Close-visit dedupe fix and eager idempotent refill of approved work on
  completion events (serial per project; the hourly sweep stays as backstop).
- **T-4** Project-scoped execute jobs through the durable dispatch claim seam,
  with atomic tenant and project cost and capacity, and #745 budget holds
  (`reserved()`) wired into the normal engineer and failover paid paths before
  any concurrency. Canary with mutually exclusive legacy and new ownership.
- **T-5** Canary of 2 independent in-flight orders per project, with file,
  symbol and dependency safety and exact-head review.

T-4 and T-5 change how execution is dispatched and how much runs at once, so
they need Sidd's yes before implementation, after T-1 has numbers to justify
them.

## Risk

T-1 is read-only plus additive receipts (low risk). T-2 changes how a blocked
visit is recorded and notified, adds a per-order claim and a typed pre-model
check (medium risk). Neither changes what is planned, approved, merged or
closed, and no repository setting is ever changed by the crew.

## Acceptance

Measured improvement, not only the absence of dead jobs: two consecutive new
sprints after T-2, on the same repo as a T-1 baseline with comparable window,
capacity, owner authorization and risk, with no manual recovery and higher
verified merged-and-released completion than the baseline. Without a
comparable baseline the result is unverified, not a pass.
