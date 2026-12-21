# Crew ships end to end (RCA #4)

## Why

The crew ships nothing. RCA #4 (Dec 21, 2026) traced one unit of work through planning →
approval → dispatch → execution → PR → review → merge on both fleets and found the pipeline's
middle works — hello-minions merged two crew PRs through it — but the design is a supervised
pipeline whose every supervision point defaults to "wait for a human," and at four points it
produces zero output even when every component works as specified:

1. **The merge end defaults to shadow.** Crew PRs open as drafts (`crews/engineer.py`), and
   the eleven autonomy merge gates default to shadow: `MINIONS_AUTONOMY` unset computes
   "would_merge" and never merges (`autonomy/gates.py`). Nothing the crew produces can merge
   itself; a human must merge every PR, forever.
2. **One engineer run per decision, ever.** `execute_approved` treats an existing engineer
   run as terminal, so a changes-requested review never re-dispatches. ts-tally PR #3 got
   changes requested on Dec 16 and no fix run appeared in four days.
3. **The repair loop's retry contract makes escalation unreachable for permanent refusals.**
   `followup_attempts` increments only when the engineer does *not* skip
   (`scheduled/pr_owner_sweep.py`), so a permanent skip — the grounding refusal on
   personas #120/#121 — never reaches the cap and never fires the escalation that exists
   for exactly this case.
4. **Founder budgets are below one work cycle.** Weekly planning throttles a project at 80%
   of caps of $0.50–$1.00/week (`minions-org/projects/*.yaml`), so planning starves before
   work starts.

Two more findings ride along: skips are silent (a sweep reports "skipped 3" and nowhere says
why — BP-3), and the Dec 20 source-of-truth flip fenced the org fleet to enqueue-only, so
founder execution must now provably flow through the minions fleet's tenant sweep over the
backfilled `tenant_projects` rows (BP-9, unverified).

The verdict: this is a **posture change, not a rebuild**. Every mechanism needed already
exists — the gates compute real verdicts in shadow, the consent record is already on the
manifest, the founder fleet already files fix decisions, the escalation path already exists,
and `post_deploy_verify` already implements the merged → deployed → verified step. This
change flips the posture and closes the three contract gaps.

## What changes

- **Merge posture (R1).** For a project with auto_merge consent on record, the autonomy
  gates run live: a crew PR whose gates all pass (review approved, CI green, risk at or
  below the project's threshold, no protected paths) is marked ready and merged by the
  crew. Protected paths — auth, payments, CI, deps, infra, migrations, secrets — still park
  for a human; that guardrail does not relax. The minionsy tenant is the pilot fleet.
- **Re-dispatch (R2).** A changes-requested review on a crew PR files a fix decision
  against the PR's existing branch (the founder `pr_followup` pattern, targeted at the same
  PR). "Engineer run already exists" is no longer terminal for that case. One active fix
  run per PR; its outcome posts back on the PR.
- **Repair-loop escalation (R3).** Consecutive identical skip reasons count toward
  `max_retries_per_pr`; at the cap the loop escalates to the owner (a question/incident in
  HQ) instead of retrying silently. Retry state persists across sweeps.
- **Skip visibility (R4).** Every engineer-run skip names its reason in the run outcome,
  and HQ shows blocked tasks as blocked, with the reason — no silent "skipped" aggregates.
- **Founder budget floor (R5).** Founder caps rise to at least one work cycle
  (~$3/week) in the five `minions-org` project YAMLs; lands as a separate org PR.
- **Founder execution proof (R6).** The change's validation plan proves the tenant sweep
  picks up an approved founder decision from the backfilled rows — or names the gap as a
  blocking task.
- **Acceptance (R7).** The change is done when the loop closes on the tenant pilot with
  zero human merge clicks, including one full changes-requested cycle. Scenarios in the
  spec.

## Out of scope

- New features beyond this posture change. The HQ Truth Engine stays a later design;
  #553 (owner-instructions intake) stays post-beta.
- The engineer-loop enforcement flip and the engineer context budget (RCA BP-4) — a
  separate change; review and CI gates in R1 are the autonomy gates' existing inputs.
- The founder approval backlog pass (BP-6) — Sidd's decision, taken in parallel; this
  change assumes founder decisions exist to execute, it does not approve them.
- The org PAT rotation (BP-8) — operations, tracked on minions-org #147.
- qxplore's stuck deploy (minions-org #40, BP-11) — project-local; quantumanic's
  `auto_merge` stays `false` until Sidd flips it.
