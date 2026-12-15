# Design: tenant control plane

These are the fixed contracts for every workstream. They are the design
PDF's C1–C5 with the amendments marked **[A#]**, explained in § Amendments.
Do not renegotiate them inside a workstream. If one is wrong, stop and
comment on #212.

## Architecture

```
                 web (Vercel)                              Postgres (Neon)
 approve ──► insert execute_approved job ─────────────►┐
 onboarding ─► insert planning + scrum jobs ──────────►│   jobs
      └─► best-effort wake: dispatch dispatcher.yml    │    ▲   │
                                                       │    │   │ claim (SKIP LOCKED)
 dispatcher.yml (every 5 min, or woken)                │    │   ▼
   minions worker --once                               │  scheduler    worker
     1. apply pending migrations                       │  materialize  run entry point in tenant_scope
     2. materialize_jobs()  ───────────────────────────┘  next run     complete / fail / defer
     3. reap stale running jobs                                        activity row per outcome
     4. claim + run due jobs until none due or time budget spent
 HQ (Crew page) ◄── next_due / recent jobs ◄──────────── jobs
```

## C1 — `jobs` table (migration `0027_job_queue.sql`)

```sql
CREATE TABLE IF NOT EXISTS jobs (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL,
  project       TEXT,                     -- NULL for tenant-wide kinds
  kind          TEXT NOT NULL CHECK (kind IN
                  ('weekly_planning','scrum','execute_approved','pr_sync')),
  run_at        TIMESTAMPTZ NOT NULL,
  status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
                  ('pending','running','succeeded','dead')),          -- [A1]
  attempts      INT  NOT NULL DEFAULT 0,
  max_attempts  INT  NOT NULL DEFAULT 3,
  dedupe_key    TEXT,
  payload       JSONB NOT NULL DEFAULT '{}',
  last_error    TEXT,                     -- redacted, ≤ 2000 chars [A9]
  outcome       TEXT,                     -- short note on success, e.g. "skipped: proposal pending" [A2]
  claimed_by    TEXT,
  claimed_at    TIMESTAMPTZ,
  heartbeat_at  TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS jobs_claim_idx ON jobs (status, run_at);
CREATE INDEX IF NOT EXISTS jobs_tenant_recent_idx ON jobs (tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe_idx
  ON jobs (dedupe_key) WHERE dedupe_key IS NOT NULL AND status IN ('pending','running');

-- Same isolation as every tenant table (see the org repo's 0015_tenant_rls):
-- permissive when app.tenant_id is unset, restricted to that tenant when set.
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON jobs
  USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
  WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
```

The migration guards `CREATE POLICY` with a `pg_policies` existence check so
it stays idempotent. `gen_random_uuid()` is built into Postgres 13+; prod is
on 17.

**Lifecycle.**

```
pending ──claim──► running ──complete──► succeeded
   ▲                  │
   │  fail, attempts < max: run_at = now + backoff
   └──────────────────┤
   │  defer (lock busy): attempts refunded
   └──────────────────┤
                      └──fail, attempts ≥ max──► dead
running with heartbeat older than 15 min ──reap──► pending (the attempt stays counted)
```

- `attempts` is incremented **at claim**. A job that crashes its worker
  therefore uses up an attempt, and a poison job ends `dead` instead of
  looping.
- Backoff after the n-th failed attempt is 5 min, then 30 min, then 2 h. With
  the default `max_attempts = 3` a job is dead after about 40 minutes (2
  retries); the 2 h step only applies when `max_attempts > 3`. This keeps
  the epic's "goes dead within ~2 h" bar reachable.
- `dead` is terminal and must reach HQ and the activity log. It is never
  deleted by any v1 code.

**Dedupe keys** (one active job per key; `[A3]`):

| kind | key | project |
|---|---|---|
| `weekly_planning` | `<tenant>:<project>:weekly_planning` | set |
| `scrum` | `<tenant>:<project>:scrum` | set |
| `execute_approved` (from approval) | `<tenant>:execute_approved:<decision_id>` | NULL |
| `execute_approved` (scheduler sweep) | `<tenant>:execute_approved:sweep` | NULL |
| `pr_sync` | `<tenant>:pr_sync` | NULL |

Ritual keys carry no period: together with "scheduler is the only producer",
that guarantees one pending occurrence per project and kind. That one row is
also what HQ reads as the next run time.

## C2 — Job store (`src/minions/jobs/`)

```python
class JobStatus(StrEnum): PENDING, RUNNING, SUCCEEDED, DEAD
class JobKind(StrEnum):   WEEKLY_PLANNING, SCRUM, EXECUTE_APPROVED, PR_SYNC

class Job(BaseModel):  # mirrors C1 columns 1:1
    ...

class JobStore(Protocol):
    def enqueue(self, job: Job) -> Job: ...
        # dedupe_key conflict with an active job = no-op returning the existing job
    def claim_due(self, *, worker_id: str, now: datetime, limit: int = 5) -> list[Job]: ...
        # pending AND run_at <= now, ordered by run_at; FOR UPDATE SKIP LOCKED;
        # sets running, claimed_by/at, heartbeat_at=now, attempts += 1. Runs UNSCOPED. [A4]
        # The worker always calls it with limit=1 [A19]: a claimed job must be the
        # one being heartbeated, or it is reaped while it waits behind a long run.
    def reap_stale(self, *, now: datetime, stale_after: timedelta = timedelta(minutes=15)) -> int: ...
        # running with heartbeat_at < now - stale_after → pending (or dead if attempts ≥ max)
    def heartbeat(self, job_id: UUID) -> None: ...
    def complete(self, job_id: UUID, outcome: str | None = None) -> None: ...      # [A2]
    def fail(self, job_id: UUID, error: str, *, now: datetime) -> Job: ...
        # redacts and truncates error; backoff → pending, or → dead
    def defer(self, job_id: UUID, run_at: datetime, *, reason: str) -> None: ...   # [A5]
        # running → pending with run_at, attempts -= 1 (not the job's fault)
    def reschedule(self, job_id: UUID, run_at: datetime) -> None: ...             # [A6]
        # pending only; used when a cadence changes
    def next_due(self, tenant_id: UUID, kind: str, project: str | None = None) -> Job | None: ...  # [A7]
        # the active (pending/running) job for that key, if any
    def last_finished(self, tenant_id: UUID, kind: str, project: str | None = None) -> Job | None: ...  # [A7]
        # latest succeeded/dead job, by run_at
    def recent(self, tenant_id: UUID, limit: int = 20) -> list[Job]: ...
```

- Backends follow the repo's store pattern: `store_postgres.py`, an in-memory
  `FakeJobStore` in `jobs/fake.py` (shared by WS2/WS3 tests), and
  `store_factory.make_job_store()`. There is no JSON backend: the queue needs
  Postgres. Without a database URL the factory returns the fake and logs a
  warning, and `minions worker` refuses to start against it.
- Every write stamps `tenant_id` explicitly. `claim_due`, `reap_stale` and the
  scheduler's listing run unscoped (they must see every tenant). Handlers run
  inside `tenant_scope(job.tenant_id)`.
- `jobs/redact.py`: `redact(text) -> str` masks GitHub tokens (`ghp_`,
  `ghs_`, `github_pat_`), Anthropic keys (`sk-ant-`), `Bearer …`, and
  `postgres(ql)://user:pass@`, then truncates to 2000 characters.

## C3 — Per-project cadence (manifest fields)

```python
planning_cadence_hours: int = Field(168, ge=1, le=720)
scrum_cadence_hours:    int = Field(168, ge=1, le=720)
```

They live on `Manifest` (`models/manifest.py`; WS2 owns this edit, **[A8]**)
and are stored in `tenant_projects.manifest_json`. A missing value means 168.
v1 sets them by SQL for test tenants only. The scheduler is the only reader.

## C4 — Scheduler (`materialize_jobs`)

`materialize_jobs(store, tenant_projects, manifests, decisions, now) -> MaterializeReport`
is pure logic against C2. It runs at the start of every `worker --once`. **[A3]**

For each tenant project and each recurring kind, it ensures exactly one
active job. If one exists, it reconciles that job's `run_at` to the
computed time (`reschedule`). Otherwise it enqueues one. The time is:

```
base     = last_finished(kind, project).run_at
           or (first-ever occurrence) tenant_projects.created_at
planning = base + planning_cadence_hours
           but never earlier than last_resolved_sprint_proposal.resolved_at + planning_cadence_hours
scrum    = base + scrum_cadence_hours
run_at   = max(that, now)          -- missed periods coalesce into one job [A10]
```

The scheduler also handles three situations beyond plain recurrence:

- **A sprint proposal is waiting.** While the project has a pending sprint
  proposal (a decision with `sprint_number` set and status `pending`), the
  scheduler materializes no planning job, and HQ shows "waiting on your
  approval of Sprint N". **[A11]**
- **The tenant just onboarded.** Onboarding enqueues planning and scrum jobs
  with `run_at = now` (C5). Their dedupe keys are the scheduler's, so the
  scheduler finds them active and adds nothing. Double-planning is
  impossible by construction. **[A12]**
- **Tenant-wide safety nets.** These replace the hourly backstop that WS6
  retires. **[A13]**
  - `execute_approved` sweep: enqueued when the tenant has approved,
    unexecuted decisions, no active execute job, and the last sweep finished
    at least 60 min ago. This catches approvals whose web insert failed, and
    decisions throttled by the open-PR cap.
  - `pr_sync`: one active job per tenant that has engineer runs not yet
    merged. It runs 60 min after the last one.

## C5 — Worker execution mapping

| kind | entry point | runs in `tenant_scope` | becomes a job failure when |
|---|---|---|---|
| `weekly_planning` | `run_weekly_planning(projects=[key])` | yes | the outcome is `error` **[A14]** |
| `scrum` | `run_scrum(projects=[key])` | yes | the outcome is `error` |
| `execute_approved` | the tenant pass of `run_tenant_execute_sweep` with `sync_prs=None` (PR sync is its own kind) | yes, under a per-tenant advisory lock **[A15]** | `report.errored > 0` or the call raises |
| `pr_sync` | `sync_pr_status` for the tenant | yes | it raises (per-PR errors are recorded in `outcome`) |

`key` is the compound manifest key `"<tenant_id>:<project>"`.

What counts as success (with `outcome` set):

- **Planning:** `submitted`, `skipped`, `throttled` (budget) and
  `dossier_very_stale` all count as success. Budget throttling must never
  dead-letter a job. **[A16]**
- **Scrum:** `recorded` counts as success.

Rules for every handler:

- **Before planning.** Re-check for a pending sprint proposal. If one
  exists, complete the job with `outcome = "skipped: proposal pending"`
  without calling the LLM.
- **Idempotent planning.** The decision created by a planning job carries
  `source_job_id` in its payload. On a retry, if a decision with that
  `source_job_id` exists, the handler completes the job without re-planning
  and without bumping the sprint counter. **[A17]**
- **Advisory lock for execute.** Take
  `pg_try_advisory_lock(hashtextextended(tenant_id || ':execute_approved', 0))`
  on a dedicated connection held for the whole pass. If it isn't granted,
  `defer` the job by 2 minutes. This replaces the serialization the shared
  `minions-cron` concurrency group gave us; without it, two workers can
  open duplicate PRs for one decision.
- **Heartbeat.** A daemon thread calls `heartbeat()` every 60 s on its own
  connection while a handler runs, because crew calls block the main thread.
- **Activity rows.** Write `job_succeeded`, `job_retrying` (with the error
  and "attempt n of max") and `job_dead` (with the error). On `job_dead`,
  also notify the operator through the existing notifier, which falls back
  to the console.
- **One job at a time [A19].** Each loop iteration claims one job
  (`limit=1`), runs it, and only then claims the next. A batch claim would
  leave jobs 2–5 `running` with a frozen heartbeat while job 1, for example
  a 10-minute engineer run, executes. Past 15 minutes they would be reaped
  without ever running: attempts burned, and another worker free to claim
  them. Parallelism comes from multiple worker runs, not from batching.
- **Time budget.** `--once` stops claiming new jobs once `--max-seconds`
  (default 1200) has elapsed, finishes the job it is running, and exits 0.
  It exits non-zero only on the worker's own errors, never on a job
  failure: those live in the queue.

## C6 — Web enqueue (approve and onboarding)

- **Approve.** After `approveDecision` succeeds, for a tenant (not the
  founder): insert `execute_approved` with `run_at = now()` and dedupe key
  `<tenant>:execute_approved:<decision_id>`, so a double-click is a no-op.
  - If the insert throws, the response is `{ ok: true, id, job: "failed",
    warning: "...could not be queued..." }`, logged as an error. It is
    never a silent `{ ok: true }`. The scheduler's hourly execute sweep
    still picks the decision up, and the warning says so.
- **Onboarding.** On completion (`web/app/api/onboard/dossier/route.ts`):
  insert `weekly_planning` and `scrum` jobs with `run_at = now()` for each
  of the tenant's projects, using the scheduler's dedupe keys. **[A12]**
- **Wake.** After a successful insert, send a best-effort
  `workflow_dispatch` of `dispatcher.yml`. A failed wake is logged, never
  surfaced: the job is durable and the next tick runs it. **[A18]**
- **Fallback flag.** With `MINIONS_DISPATCH_VIA_ACTIONS=1`, the routes send
  the pre-queue dispatches (`tenant_execute_approved.yml`,
  `tenant_bootstrap.yml`) **instead of the wake**. The job insert happens
  either way, so the queue stays the record of intent.
- The web inserts with explicit `tenant_id` (the web connects as owner with
  no GUC). `jobs` is added to `SCOPED_TABLES` in
  `web/scripts/check-tenant-scoping.mjs`.

## C7 — HQ visibility

- **Tenant "Next planning / Next scrum".** Read `next_due` from the queue,
  never the cron JSON:
  - a pending job → "Wed 14:00 UTC (in 2d 3h)";
  - a running job → "running now";
  - no job, because a proposal is waiting → "waiting on your approval of
    Sprint N".
- **Jobs panel on the Crew page.** The tenant's 20 most recent jobs: kind,
  project, status, run_at, attempts/max. `outcome` on success; the
  redacted `last_error` (first 500 characters, expandable) on retrying or
  dead jobs. Dead jobs are pinned at the top until a newer job of the same
  key succeeds.
- **Activity feed.** Renders `job_retrying` and `job_dead` like the existing
  missed-ritual incident.
- **The founder** keeps the JSON-based displays from #205.

## Amendments to the approved design

| # | Change | Why |
|---|---|---|
| A1 | Statuses are `pending/running/succeeded/dead`; `claimed` and `failed` are dropped. A job waiting to retry is `pending` with a future `run_at` and `last_error` set. | A `failed` row sat outside the dedupe index, so the scheduler could enqueue a duplicate while a retry was pending. `claimed` had no reader. |
| A2 | Adds an `outcome` column and `complete(..., outcome)`. | HQ must say "skipped: proposal pending" or "throttled", not just "succeeded". |
| A3 | The scheduler is the only producer of recurring jobs; the worker does not enqueue follow-ups; dedupe keys carry no period. | Two producers would disagree on keys. Owner decision, 2026-12-07. |
| A4 | Claim and reap run unscoped; handlers run scoped. | The claim has to see every tenant. |
| A5 | Adds `defer()`, which refunds the attempt. | A busy lock isn't a failure. |
| A6 | Adds `reschedule()`. | Pending future jobs must follow cadence changes. |
| A7 | `next_due` returns the job, with an optional project; adds `last_finished`. | Ritual jobs are per project; HQ needs the status, not only the time. |
| A8 | WS2 owns the `Manifest` field edit. | No workstream owned `models/manifest.py`. |
| A9 | Errors are redacted and truncated before storage. | Tenants read them in HQ. |
| A10 | Missed periods coalesce: `run_at = max(computed, now)`. | A worker outage must not replay every missed hour. |
| A11 | No planning while a sprint proposal is pending; the next one is due one interval after it is resolved. | Hourly cadence otherwise stacks proposals and burns budget. Owner decision. |
| A12 | Onboarding enqueues the first planning and scrum jobs. | Bootstrap had the same fire-and-forget gap as #197, and this rules out double-planning. Owner decision. |
| A13 | The scheduler materializes hourly `execute_approved` sweeps and `pr_sync`. | Retiring the #205 backstop otherwise drops its two safety nets. C4 named `pr_sync` but nothing created it. |
| A14 | Per-project `error` outcomes fail the job. | Both ritual entry points catch errors and return them; otherwise every failure would read as `succeeded`. |
| A15 | Per-tenant advisory lock around execute. | Parallel workers would otherwise open duplicate PRs. |
| A16 | Budget throttling counts as success. | Sandbox tenants hit the $2 cap within hours at 1-hour cadence. |
| A17 | Planning is idempotent through `source_job_id`. | A retry after a partial success would duplicate the proposal. |
| A18 | Enqueue, then a best-effort wake dispatch. | A 5-minute cron (often delayed 10–30 min) would make approval → PR slower than today. Owner decision. |
| A19 | The worker claims one job per loop iteration (`limit=1`). | With a batch claim, the jobs waiting behind a long run keep a frozen heartbeat and are reaped without running (review of #215). |

## Runner, concurrency and cutover

- **`dispatcher.yml`.**
  - Triggers: `schedule: '*/5 * * * *'` plus `workflow_dispatch` (the wake).
  - Runs `minions worker --once --max-seconds 1200` through `_cron-shared.yml`
    with `run_when_cron_disabled: true`. Without it the repo's
    `MINIONS_DISABLE_CRON` skips every run.
  - No concurrency group: overlapping runs are parallel workers, made safe
    by SKIP LOCKED and the execute lock, and bounded by job length. It must
    **not** join `minions-cron`, which would serialize it behind everything
    else and cancel pending wakes.
- **Coexistence.** Until cutover, the hourly `tenant_execute_approved.yml`
  schedule (#205) stays on and the worker does not run. At cutover both
  switch in one PR (WS6). Running both would let the backstop and the
  worker execute the same decision.
- **Rollback.** Set `MINIONS_DISPATCH_VIA_ACTIONS=1` and revert the WS6 PR.
  The backstop schedule returns and the queue simply stops being drained.
  Jobs stay in place for a later retry.

## Testing strategy

- Unit tests use `FakeJobStore`, which implements the lifecycle exactly
  (claim ordering, dedupe, backoff, reap) so that WS2 and WS3 test against
  it.
- `tests/test_jobs_store_postgres.py` runs only when
  `MINIONS_TEST_DATABASE_URL` is set (skipped in CI, which has no database
  and gets no new secrets). The WS1 PR must paste a passing run against a
  throwaway Neon branch. It covers two concurrent claimers in two
  connections, dedupe under concurrency, reap, and RLS (a scoped session
  sees only its own tenant's jobs).
- Web: `node --test` scripts in `web/scripts/`, in the repo's existing
  style.

## Known risks

- **GitHub cron reliability.** Five-minute schedules are routinely delayed
  and occasionally dropped; the wake path covers user-initiated work. v2
  replaces the runner with an always-on `minions worker` container. Nothing
  above depends on Actions beyond "something runs `worker --once`".
- **Migration drift between repos.** The public repo lacks the org repo's
  tenant migrations (`0012_tenants` … `0025`); prod has both sets. `0027`
  depends on none of them. Going forward, this repo owns the migration
  numbers it ships.
- **Tenant planning spend.** acme-labs's three planning runs on Dec 4–5
  recorded no cost rows (they predate #183's cost changes). Acceptance step
  4 verifies this explicitly instead of assuming it.
