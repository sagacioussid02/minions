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
- The last 7 days hold 242 scrums and 16 sprint plannings, and no retro.
- A plan has features, bugs, tech debt, ops and docs. It has no rule for feature
  flags, cost work or security, and no honest "not applicable".

## What changes

1. **Knowledge refresh (K-1, K-2).** Deterministic collectors write versioned
   baselines for opted-in projects, with one transactional write path, a
   source and generation fence, a content fingerprint, and a refresh receipt of
   its own. No model calls, no spend.
2. **Pinned read in planning (K-3).** For opted-in projects, weekly planning
   pins one baseline, shows the crew a bounded set of labelled facts, and
   records which of those presented facts each order cites. Shadow only. This
   is the first consumer; the others are named tasks with their own tests.
3. **Retro and lessons (K-4, K-5).** At the terminal close receipt, a frozen
   retro record and at most five scoped lessons per seat, each citing receipts.
   Lessons are presented, cited, applied and verified as distinct states.
4. **Sprint contract (K-6).** The floor convergence Muse recorded on Dec 28,
   made normative and recorded in shadow, plus the category mix with honest N/A.
5. **Outcome contracts (K-7).** Typed behavior, rollout and finops checks with
   proof semantics, after the #747 evidence repair.

## Rollout and the owner's decision

Sidd's decision (Dec 28, recorded by Muse): yes to the knowledge refresh
running in production, writing only the new intelligence tables, with zero
model spend, **after this spec is green**, with a scoped cohort and a verified
kill switch. So:

- Nothing is on by default. Refresh and the planning read path run only for
  projects named in an explicit cohort (K-2). Unset, empty or malformed means
  off.
- Turning a cohort on, or widening it, is a settings change made by the owner
  or by Muse on his recorded word. The builder never changes it.
- Off is a true rollback: no refresh, no read, planning exactly as before.

## Not in this change

- Enrollment, `startup_mode`, consent, caps, cadence, crons, repo settings and
  secrets do not change. `beta-startup-lifecycle` (#724) stays the authority on
  the Beta/Alpha lifecycle and on an enrolled project's first baseline.
- No second database or scheduler, and no `ALTER` of an existing table. One new
  additive table holds refresh receipts (K-2).
- Dispatch, locks and concurrency are #751. The Crew Room is #752.
- The live floor, the small-repo cap and approval policy stay as they are.
  Gates on citations or the contract are a later task that needs the owner's
  yes.

## Open questions for the owner

1. **Cost evidence.** Should infra/cost work read the tenant's cloud billing
   (a new read-only connection), or stay with repo and CI evidence for Beta?
   Until answered, only repo and CI evidence is used.
2. **Feature flags.** May the crew add a minimal in-repo flag module to a
   project that has none, or only use a mechanism the project already has?
   Until answered, only an existing mechanism is used.

## Risk

Each task names its risk. Anything that changes how existing sprints are
planned, approved or closed, alters an existing table, or widens the cohort
goes to the owner first.
