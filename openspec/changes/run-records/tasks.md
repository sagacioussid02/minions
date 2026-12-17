# Run records: tasks

One PR per task, based on `main`.

- [x] **0. Migration** `runs`, `run_events`, `cost_log.run_id`, `jobs.run_id`. Includes
  CHECK constraints for the state rules, RLS, grants and indexes (tenant + project + state;
  `parent_id`; `cost_log.run_id`). Add both tables to SCOPED_TABLES.
- [x] **1. Store and API** `src/minions/runs/` (model, JSON store, Postgres store, factory,
  `api.py` with `run_scope`, `current_run`, `step`, `wait`, `resume`, `adjust`, `fail`).
  A store error never breaks the work. Unit tests for the state rules.
- [x] **2. Worker and cost** Every claimed job opens a `job` run, and retries are events on
  it. `cost.py` writes `run_id` from `current_run()`. A test checks that a fake LLM call
  inside a job is attributed to the job's run.
- [ ] **3. Engineer, PR, review, merge runs** `execute_approved` (and the tenant sweep in `tenant_execute`) open
  `sprint_task`; PR open → `pr` child (waiting on CI or review); `pr_review_loop` →
  `review` children; both merge paths → `merge` child. A refused merge is `policy` and
  names the gate.
- [ ] **4. Planning, summary and direction runs** `weekly_planning`, `progress_summary` and
  `direction draft` open their runs.
- [ ] **5. Machinery-first** Classify failures in the worker, `_escalate_blocked_run` and
  `pr_owner_sweep._escalate`. Machinery causes requeue; dead jobs go to the operator only.
  Add a test over every `QuestionRecord(` site.
- [ ] **6. One spend query** `web/lib/runs.ts`. Move every `FROM cost_log` read to it.
  Add the Unattributed line, a reconcile test, and a tripwire against new direct
  `cost_log` reads.
- [ ] **7. Now strip and run page** The project page strip and `/hq/runs/[id]`. Stalled
  detection; no ETAs.
