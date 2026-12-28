# Proposal: Company Knowledge + Sprint Contract (#750)

## Why

Owner direction (Sidd, Dec 28): the crew has to visibly *know* the project.
Today it doesn't. Measured on production, Dec 28:

- The project intelligence layer (#733–#741) is merged and tested, but all six
  `project_intelligence_*` tables hold 0 rows. Nothing runs the collectors and
  no planner, engineer or chat path reads `intelligence.query` (its docstring
  says so).
- `agent_learning` holds 2,030 rows. Most are event logs ("order X ended as
  review"), `last_used_at` is empty on every row and one row was ever
  superseded. The planner reads the top 10 per project as raw text.
- The last 7 days hold 242 scrums and 16 sprint plannings, and no retro. Scrums
  repeat stale status.
- A plan has features, bugs, tech debt, ops and docs. It has no rule for
  feature flags, cost work or security, and no honest "not applicable".

A strong model given only the repo knows about as much as the crew does. The
knowledge layer is what makes the crew different, and it is switched off.

## What changes

1. **Knowledge refresh (K-1, K-2).** The deterministic collectors run on each
   project's default-branch SHA after a verified merge and once a day, and write
   a versioned baseline through the existing intelligence store. Legacy
   projects get baselines too, keyed by the `tenant_projects` uuid and
   generation they already have. No model calls, no spend.
2. **Pinned read in planning (K-3).** Weekly planning pins the current baseline
   at run start and reads it only through `intelligence.query`. Each plan item
   may cite fact ids; ids outside the pinned baseline are rejected visibly. The
   decision records which baseline version it was planned from.
3. **Retro and lessons (K-4, K-5).** At sprint close a retro record is built
   from the sprint's receipts and yields at most five lessons per role, each
   citing its sources. Lessons supersede the event rows they summarize, are
   stamped when a planner or engineer reads them, and decay when unused.
4. **Sprint contract (K-6).** A plan names an item, or an evidenced N/A, for
   feature, fix, devops, infra/cost, docs and security. Cost items rest on
   measured repo or CI evidence only. Merged and released stay distinct.
5. **Outcome contracts (K-7).** Work-order checks gain small typed outcome
   kinds (behavior, rollout, finops) proven only by deterministic receipts.

## Not in this change

- Enrollment, `startup_mode`, consent, caps, cadence, crons, repo settings and
  secrets do not change. `beta-startup-lifecycle` (#724) stays the authority on
  the Beta/Alpha lifecycle; this change implements parts of its
  `beta-project-intelligence` tasks 2 and 6 for every project, enrolled or not,
  and amends that spec rather than forking it.
- No second store, database or scheduler. Refresh is a job kind on the existing
  durable job queue.
- Dispatch, locks and concurrency are #751. The Crew Room is #752.
- The small-repo cap and floor formula stay as they are in this change. K-6
  records what a capacity-based target would have been, in shadow, so the
  change can be argued from data later.

## Open questions for the owner

1. **Cost evidence.** Should infra/cost work read the tenant's cloud billing
   (a new read-only connection), or stay with repo and CI evidence for Beta?
   Until answered, K-6 uses repo and CI evidence only.
2. **Feature flags.** May the crew add a minimal in-repo flag module to a
   project that has none, or only use a flag mechanism the project already has?
   Until answered, K-6 requires a flag only where a mechanism already exists,
   and otherwise records "no flag mechanism" as an open item for the owner.

## Risk

Low to medium per PR, except where marked. Each task names its risk. Anything
that changes how existing sprints are approved or closed, or alters existing
tables, goes to the owner first.
