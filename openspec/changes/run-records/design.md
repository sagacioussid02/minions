# Run records: design

## D1. Tables

```sql
runs(
  id            uuid PK,
  tenant_id     uuid NOT NULL,           -- passed explicitly (no GUC default)
  project       text,                    -- null for tenant-wide work
  kind          text NOT NULL,           -- job | analysis | plan | direction | sprint_task
                                         -- | pr | review | merge | summary | other
  parent_id     uuid NULL REFERENCES runs(id),
  subject       jsonb NOT NULL DEFAULT '{}',  -- {job_id, decision_id, pr_url, pr_number, task_id, ...}
  title         text NOT NULL,           -- what the owner reads: "Sprint 4 task: Round half-even"
  actor         text,                    -- crew seat or system process: "engineer@proj", "pr_review_loop"
  state         text NOT NULL CHECK (state IN
                  ('queued','running','waiting','succeeded','failed','cancelled')),
  waiting_on    jsonb NULL,              -- required when state = 'waiting'
  failure       jsonb NULL,              -- required when state = 'failed'
  attempts      int NOT NULL DEFAULT 0,
  heartbeat_at  timestamptz,
  created_at, started_at, finished_at, updated_at timestamptz
)
run_events(
  id bigserial PK, run_id uuid NOT NULL, tenant_id uuid NOT NULL,
  at timestamptz NOT NULL, step text NOT NULL,
  status text NOT NULL CHECK (status IN
    ('started','done','retried','adjusted','waiting','resumed','failed','note')),
  detail jsonb NOT NULL DEFAULT '{}'
)
ALTER TABLE cost_log ADD COLUMN run_id uuid NULL;   -- indexed
ALTER TABLE jobs     ADD COLUMN run_id uuid NULL;
```

- CHECK constraints enforce the invariants: `waiting` requires `waiting_on`, `failed`
  requires `failure`, and terminal states require `finished_at`. A state can't be implicit,
  because the table refuses it.
- RLS `tenant_isolation`, `minions_app` grants and the tenant-scoping tripwire
  (SCOPED_TABLES) follow the existing pattern.

### waiting_on

```json
{"kind": "owner_answer" | "owner_approval" | "ci" | "review" | "retry_at" | "run" | "external",
 "ref": "<question id | decision id | PR number | run id | ISO time>",
 "summary": "QA review on PR #12",
 "since": "<time>"}
```

### failure

```json
{"step": "preflight.test", "kind": "machinery" | "work" | "policy",
 "summary": "pytest exited 2: ImportError in tests/test_x.py",
 "evidence": "<= 4 KB, redacted with jobs/redact.py; links to PR, logs, CI run>",
 "at": "<time>", "attempt": 2}
```

- `machinery`: our side broke. Parse errors, provider and API errors, timeouts, a lost
  worker, a database or GitHub outage, invalid structured output after retries.
- `work`: the work itself failed. Tests fail on the patch, review requests changes, a merge
  conflict can't be resolved.
- `policy`: a gate or permission refused. Merge not allowed, a protected path, a freeze,
  over budget.

## D2. The API (`src/minions/runs/`)

`model.py`, `store.py` (JSON), `store_postgres.py`, `store_factory.py`, plus `api.py`:

```python
with run_scope(kind, title, project=..., tenant_id=..., parent=..., subject=..., actor=...) as run:
    run.step("preflight.install")          # event: started → done on exit of the step block
    run.wait(kind="ci", ref=pr_number, summary="CI on PR #12")   # state waiting
    run.resume()
    run.adjust("retried engineer with preflight output")          # adjusted event
    run.fail(step, kind, summary, evidence)                        # explicit
# Leaving the block normally → succeeded (unless waiting or failed was set).
# An exception → failed, kind="machinery" unless a typed error says otherwise.
```

- `current_run()` is a contextvar, like `cost.set_attribution`.
- `cost.set_attribution` and the cost callback read `current_run()` and write `run_id` on
  every `cost_log` row. No crew needs to change for spend to be attributed.
- Writing a run never breaks the work. A store error is logged and the work continues (the
  existing rule for optional subsystems). The heartbeat comes from the worker's existing
  heartbeat thread.

## D3. Where runs are created in this change

| Flow | Run | Children |
|---|---|---|
| Worker `_run_job` | one `job` run per job, whose id is the job's id (so `jobs.run_id` is not needed for it); retries are `retried` events on the same run | whatever the handler opens |
| `execute_approved` (and the tenant sweep in `tenant_execute`) | `sprint_task` run per decision or issue | `pr` run when the PR opens |
| PR review loop | `review` run per reviewer per head SHA | under the `pr` run |
| Merge (`pr_review_loop`, `autonomy/act.py`) | `merge` run | under the `pr` run; a refused merge is `failed` with kind `policy` and the gate that refused |
| Weekly planning, progress summary, direction draft | `plan` / `summary` / `direction` run | none |

How: `make_engineer_runs_store()` wraps the store so every save and update mirrors the
record into its runs (`runs/mirror.py`): one choke point for every sweep. Run ids are
derived (`uuid5`) from the task, the PR URL, the reviewer and round, and the merge attempt,
so separate sweeps find the same run. `execute_approved` opens the task run before the
engineer works, so the engineer's LLM spend is metered to it.

A PR's run stays `waiting` (on CI, a review, the owner's merge) until it is merged or closed.
That gives the Now strip its state.

## D4. Machinery-first

- **The worker** classifies by exception type. `JobFailedError` / `JobBlockedError` keep
  their current meaning. Any other exception is `machinery`. A machinery failure is retried
  with the job's backoff. When attempts run out, the run is `failed` (machinery) and the
  existing `_notify_dead` alert goes to the **platform operator**, not to the tenant owner.
- **`execute_approved._escalate_blocked_run`** and **`pr_owner_sweep._escalate`** check the
  failure kind first. A machinery cause (the skip reason comes from a parse failure, an LLM
  outage, a GitHub 5xx, or a preflight that could not install) requeues the work and records
  the failure on the run. Only `work` causes the crew can't resolve may become a question,
  and that stays the case until `engineer-loop` reroutes them to the PE.
- **The owner's view** of a machinery failure: "Minions hit a problem on our side and is
  retrying (attempt 2 of 3)". It links to the run. There is no question and nothing to do.

A test enumerates every `QuestionRecord(` construction site and asserts each one is fed only
by a `work` or `policy` cause.

## D5. One source of truth for spend and state

- `web/lib/runs.ts` holds the shared queries: `projectSpend(tid, project, window)`,
  `runSpend(runId)`, `nowAndWaiting(tid, project)`.
- Every page that shows spend (project page, Home, Activity, replay as-of) calls these.
  A test fails if `FROM cost_log` appears outside `runs.ts` and the as-of module.
  The only other reads use `cost_log` to learn which projects or roles exist; each
  carries a `-- presence, not spend` marker on its line and may never sum money.
- Spend = `SUM(cost_usd)` grouped by run. Rows with no run show as an "Unattributed" line.
  It should trend to zero, and the reconcile test asserts that the per-run sum plus
  unattributed equals the project total.

## D6. UI

- **Now strip** on `/hq/projects/[slug]`. Running and waiting runs, newest first: title,
  actor, state, what it waits on and since when ("Waiting on QA review on PR #12 · 3h").
  A run whose heartbeat is older than 15 minutes shows "Stalled at <last step>".
- **Run page** `/hq/runs/[id]`: the parent chain, the children, the event timeline, the
  failure (step, kind, summary, evidence), attempts and cost.
- The honesty rule applies: no ETAs. A run with no events yet says "Queued", not a guess.

## D7. Rollout

1. Migration and store. Runs are written in shadow: nothing reads them yet.
2. Worker, cost and the flows in D3 write runs.
3. Machinery-first rerouting (D4).
4. Web: shared spend queries, then the Now strip and run page.

Each step is safe alone. If the runs store is down, the work runs as it does today.
