# Run records: one record per unit of work

Owner decision (Dec 17, 2026), redesign Phase 0. The first design goal of the redesign is
debuggability. For any project, an owner or a developer must be able to answer "what is the
crew doing right now, and what is it waiting on?" at a glance. Every stall must say where it
stopped and why. Today that answer is spread over five stores and has to be pieced together
from them.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| One record per unit of work | `jobs` (lifecycle pending → running → succeeded / dead), `engineer_runs` (payload with `review_status`, `merge_blocked_reason`, `escalated_question_id`), decisions, `activity_log` | Each tracks state its own way. Nothing links a job to the engineer run it started, or the run to its PR, its reviews and its merge |
| Explicit states | `jobs.status`; `engineer_runs.payload.review_status` | "Waiting" is implicit: a run waiting on CI, a review, an owner answer or a retry looks the same as one that is stuck |
| A failure names the step and the evidence | `jobs.last_error` (one string); `merge_blocked_reason` | No step, no evidence, no failure kind. Retries overwrite `last_error`, so earlier attempts are lost |
| Machinery-first | Job retries with backoff | `execute_approved._escalate_blocked_run` turns "engineer crew skipped" into a question for the owner, even when the cause was a parse or infrastructure failure. `pr_owner_sweep._escalate` does the same after its retries |
| Spend is auditable | `cost_log` (one row per LLM call, tagged with project, role and `decision_id`) | Calls that are not about a decision (scrum, summaries, direction, reviews) can't be traced to a unit of work. Totals per page are computed by separate queries |
| One source of truth | Shared queries in places | Spend and state are computed in several web queries (`queries.ts`, `queries-asof.ts`, `project-page.ts`) that can disagree |

## What changes

1. **A `runs` table.** Every unit of work is a run: job, analysis, plan, direction meeting,
   sprint task, PR, review, merge.
   - Runs nest through `parent_id`, so a sprint task's PR, reviews and merge are its
     children.
   - A run has one explicit state: `queued`, `running`, `waiting`, `succeeded`, `failed` or
     `cancelled`.
   - A `waiting` run always says what it waits on: an owner answer, an owner approval, CI, a
     review, a retry time or another run.
2. **Run events.** An append-only list of steps per run: started, step done, retried,
   adjusted, waiting, failed. Retries and adjustments are recorded, never overwritten.
3. **Failures are typed.**
   - Every failure records the step, a kind (`machinery`, `work` or `policy`), a one-line
     summary and the evidence.
   - Machinery failures (parse, infrastructure, timeouts, provider errors) are retried or
     requeued by the system. After the last attempt they go to the platform operator. They
     are never turned into a question or task for the owner.
4. **Spend per run.** Every LLM call records the run it belongs to. Per-project spend is the
   sum over runs, and every page reads it from one shared query. A call with no run is
   counted as "unattributed", so the gap stays visible and can be fixed.
5. **Now and waiting.**
   - A strip on each project page lists the runs that are running or waiting, with what they
     wait on and for how long.
   - Each run has its own page with the timeline of its events, its failure and its cost.

## Out of scope

- Replacing `jobs` or `engineer_runs`. They stay, and each row points to its run.
- Run records for analysis, the dossier, presets and other flows that later changes add.
  Each of those changes creates its runs through the API defined here.
- Retention and archiving: runs are kept. Revisit when the table size matters.

## Impact

- New migration (`runs`, `run_events`; `cost_log.run_id`; `jobs.run_id`).
- New `src/minions/runs/` package with the 3-file store pattern.
- Touches: the worker, `cost.py`, `execute_approved`, `pr_owner_sweep`,
  `pr_review_loop`, `autonomy/act.py` and the web spend queries.
- New web: the Now strip on the project page and `/hq/runs/[id]`.
