# Tasks: tenant control plane

Rules, unchanged from the design:

- One chunk = one branch = one **draft** PR off the latest `main`, with a
  filled PR template.
- Each PR passes the full pytest suite, ruff, mypy (no new errors), `tsc
  --noEmit`, eslint, and `pnpm check:tenant-scoping`.
- No new secrets. No changes to `beta_access`, setup, or the Streamlit
  dashboard. Founder paths keep working.
- File ownership is exclusive. If you need a file you don't own, ask on #212.
- Contracts are in `design.md`. A contract problem goes on #212; don't
  diverge.

## Dependency graph and timeline (to Dec 15)

```
Chunk 0 (contracts) ── Chunk 1 WS1 store ──┬── Chunk 2 WS2 scheduler ──┐
                                           ├── Chunk 3 WS3 worker ─────┼── Chunk 6 WS6 cutover ── Chunk 7 acceptance
                                           ├── Chunk 4 WS4 web enqueue ┤
                                           └── Chunk 5 WS5 HQ ─────────┘
```

**Critical path: Chunk 3 (worker).** Everything else parallelizes around the
fake store, but cutover and acceptance stack behind the worker. Chunk 3
therefore starts on Dec 8 against `FakeJobStore` (from Chunk 1's first
commit), not after Chunk 1 merges. A slip anywhere lands in the Dec 12–14
buffer.

| Day | Target |
|---|---|
| Dec 7 | Chunk 0 merged; Chunk 1 in review, with `jobs/models.py` and `jobs/fake.py` pushed first |
| Dec 8 | Chunks 2, 3, 4 and 5 all in progress against the fake store and the C1 schema |
| Dec 9 | Chunks 1, 2, 4 and 5 merged; Chunk 3 in review |
| Dec 10 | Chunk 3 merged; Chunk 6 cutover on a test tenant |
| Dec 11 | Chunk 7 acceptance run; fixes |
| Dec 12–14 | Buffer: second acceptance run on a clean tenant; acme-labs migrated |
| Dec 15 | Beta |

---

## Chunk 0 — Contract lock

Owner: the epic owner. Files: `openspec/changes/tenant-control-plane/**`.

- [ ] 0.1 Review and merge this OpenSpec. `design.md` is the contract.
- [ ] 0.2 Post on #212 that `design.md`'s amendments table (A1–A19) is
      canonical and supersedes the earlier "Design v2" comment's list,
      including its numbering, and that A8 (manifest fields in WS2) replaces
      that comment's WS7.
- [ ] 0.3 Decide where the acceptance tenant lives: a paid-plan tenant, or a
      free tenant with `sandbox_budget_usd` raised for the test.

## Chunk 1 — WS1: Job queue store

Owns `src/minions/db/migrations/0027_job_queue.sql`, `src/minions/jobs/**`,
`tests/test_jobs_store.py` and `tests/test_jobs_store_postgres.py`.

- [ ] 1.1 Migration `0027_job_queue.sql`: the C1 schema, CHECK constraints,
      indexes, and the RLS policy guarded by a `pg_policies` existence check.
- [ ] 1.2 `jobs/models.py`: `Job`, `JobStatus`, `JobKind`, and the
      dedupe-key helpers (`ritual_key`, `execute_key`, `sweep_key`,
      `pr_sync_key`). Every other chunk builds keys through these helpers
      only.
- [ ] 1.3 `jobs/redact.py`: `redact()` per C2.
- [ ] 1.4 `jobs/store_postgres.py`: all C2 methods.
  - `claim_due` uses `UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP
    LOCKED LIMIT n) RETURNING *`.
  - `enqueue` uses `INSERT … ON CONFLICT DO NOTHING`, then selects the
    active job for the key.
  - `tenant_id` is stamped explicitly on every write.
- [ ] 1.5 `jobs/fake.py`: `FakeJobStore` with identical lifecycle semantics
      (dedupe, ordering, backoff, reap, defer, reschedule).
- [ ] 1.6 `jobs/store_factory.py`: `make_job_store()`, following the repo's
      factory pattern.
- [ ] 1.7 `tests/test_jobs_store.py`, written against the fake and
      parametrized so the same cases run against Postgres when available:
  - dedupe no-op returns the existing job; a new job is allowed once the
    old one is terminal;
  - future jobs are not claimed; claims come in `run_at` order;
  - claim increments `attempts`;
  - `fail()` goes pending (+5m) → pending (+30m) → dead, with
    `max_attempts = 3`;
  - `defer` refunds the attempt;
  - `reap_stale` at 15 min, including dead when out of attempts;
  - `reschedule` only touches pending jobs;
  - `redact` masks each secret pattern and truncates.
- [ ] 1.8 `tests/test_jobs_store_postgres.py`, skipped unless
      `MINIONS_TEST_DATABASE_URL` is set:
  - two threads with two connections claim concurrently and never get the
    same job;
  - concurrent enqueue with the same key leaves one active row;
  - RLS: a scoped session sees only its own tenant's jobs.
  - Paste a passing run from a throwaway Neon branch into the PR.

Accept: 1.7 green in CI, 1.8 green against a real Postgres, and the
migration applies twice without error.

## Chunk 2 — WS2: Scheduler and cadence fields

Owns `src/minions/scheduled/scheduler.py`, `tests/test_scheduler.py`, and
the two new fields in `src/minions/models/manifest.py` (only that edit,
[A8]).

- [ ] 2.1 `Manifest`: add `planning_cadence_hours` and
      `scrum_cadence_hours` (C3), with validation tests (0 and 721 are
      rejected; a missing value means 168).
- [ ] 2.2 `materialize_jobs(store, tenant_projects, manifests, decisions,
      now)` per design C4. The `decisions` input is a small read model:
  - pending sprint proposals per (tenant, project), with sprint number;
  - last resolved sprint proposal time;
  - approved, unexecuted decision count per tenant;
  - unmerged engineer-run count per tenant.

  Add a thin loader `load_scheduler_inputs()` that reads these in one
  unscoped pass.
- [ ] 2.3 Reconcile existing pending jobs: `reschedule` when the computed
      `run_at` differs. Never touch running jobs.
- [ ] 2.4 Safety nets (A13): the hourly `execute_approved` sweep when there
      are approved decisions, and hourly `pr_sync` when there are unmerged
      runs.
- [ ] 2.5 `tests/test_scheduler.py` (fake store, injected `now`) covering
      every scheduler scenario in `specs/control-plane/spec.md`:
  - hourly stability over 12 calls;
  - weekly not yet due;
  - outage coalescing;
  - cadence change;
  - pending proposal blocks planning;
  - after approval, due at resolved + interval;
  - onboarding jobs present → nothing added;
  - first-ever occurrence from `created_at`;
  - safety nets appear and disappear with their conditions;
  - the founder is never included.

Accept: every scenario above is green; no I/O in `materialize_jobs`.

## Chunk 3 — WS3: Worker

Owns `src/minions/scheduled/worker.py`, the `worker` command in
`src/minions/__main__.py` (the only chunk touching `__main__.py`), and
`tests/test_worker.py`.

- [ ] 3.1 `minions worker [--once] [--worker-id ID] [--max-seconds 1200]`.
      The loop claims with `limit=1` per iteration (A19). It refuses to start without a database URL.
      `--worker-id` defaults to `gha-<run_id>` or `<hostname>-<pid>`.
- [ ] 3.2 Each run, in order:
  1. `_apply_pending_migrations()` (from #208);
  2. `materialize_jobs(load_scheduler_inputs())`;
  3. `reap_stale`;
  4. claim and run jobs in a loop until none are due or the time budget is
     spent.
- [ ] 3.3 Handlers per design C5. For each one:
  - the result-to-failure mapping (A14, A16);
  - planning's pending-proposal pre-check and `source_job_id` idempotency
    (A17), threaded through `run_weekly_planning` without changing its
    public signature: add `source_job_id` as an optional keyword argument
    stamped on the decision;
  - the execute advisory lock with `defer` (A15).
- [ ] 3.3a Acceptance hook: when `MINIONS_ALLOW_FORCED_JOB_ERRORS=1` and
      a job's payload has `force_error`, the handler raises that message
      before doing any work. With the env var unset (the default and in
      production), the payload key is ignored. Test both cases.
- [ ] 3.4 Heartbeat daemon thread (60 s) on its own connection; it stops
      when the handler returns.
- [ ] 3.5 Activity rows `job_succeeded`, `job_retrying` and `job_dead`
      (payload: job_id, kind, project, attempt, max_attempts, error or
      outcome). `job_dead` also calls the notifier.
- [ ] 3.6 Exit codes: 0 unless the worker itself failed (migrations,
      database unreachable). Job failures live in the queue.
- [ ] 3.7 `tests/test_worker.py` (fake store, stubbed entry points):
  - each kind maps to the right entry point inside `tenant_scope`;
  - an `error` outcome fails the job; `throttled` succeeds with an outcome;
  - a raise is recorded with an activity row;
  - the third failure → dead, and the notifier is called;
  - planning is skipped while a proposal is pending;
  - a retry finds `source_job_id` and does not re-plan;
  - a busy lock → defer, with the attempt refunded;
  - `--once` drains only due jobs and exits;
  - jobs are claimed one at a time: with three due jobs, two are still
    `pending` while the first runs (A19);
  - `--max-seconds` stops claiming;
  - migrations are applied first.
- [ ] 3.8 A manual end-to-end check on a test tenant (not CI): a due
      planning job produces a real proposal. Paste the job row and the
      decision id into the PR.

Accept: 3.7 green, 3.8 evidence in the PR, and the full suite green.

## Chunk 4 — WS4: Web enqueue (approve and onboarding)

Owns `web/lib/jobs.ts`, `web/app/api/decisions/[id]/approve/route.ts`,
`web/app/api/onboard/dossier/route.ts` (the bootstrap call only), and
`web/scripts/jobs-enqueue-test.cjs`.

- [ ] 4.1 `web/lib/jobs.ts`:
  - `enqueueJob(db, {tenantId, kind, project, runAt, dedupeKey, payload})`:
    `INSERT … ON CONFLICT DO NOTHING`, then returns the active job;
  - key helpers mirroring `jobs/models.py` exactly, with a test pinning
    identical strings;
  - `wakeWorker()`: a best-effort dispatch of `dispatcher.yml`.
- [ ] 4.2 Approve route (C6): insert `execute_approved`, then wake. On an
      insert failure, respond `{ ok: true, id, job: "failed", warning }`.
      With `MINIONS_DISPATCH_VIA_ACTIONS=1`, dispatch
      `tenant_execute_approved.yml` instead of the wake. Keep #205's
      `engineer_dispatch` recording. The founder path is unchanged.
- [ ] 4.3 Onboarding (`onboard/dossier/route.ts`): enqueue `weekly_planning`
      and `scrum` (`run_at` now) per project, then wake. With the flag on,
      dispatch `tenant_bootstrap.yml` instead of the wake.
- [ ] 4.4 `web/scripts/jobs-enqueue-test.cjs`:
  - approving inserts exactly one job (double-click → one);
  - an insert failure → `job: "failed"` plus a warning;
  - a wake failure is not surfaced;
  - flag on → the old dispatch and no wake;
  - onboarding enqueues two jobs per project;
  - keys match the Python helpers.
- [ ] 4.5 Update the existing `approval-test.cjs` for the new imports.

Note: until Chunk 6 creates `dispatcher.yml`, the wake dispatch fails
harmlessly (it is logged). Production runs with the flag **on** until
cutover (see Cutover).

## Chunk 5 — WS5: HQ job visibility

Owns `web/lib/job-queries.ts`, the Crew page schedule block
(`web/app/hq/crew/page.tsx`, `web/components/crew/CrewBoard.tsx`), a new
`web/components/crew/JobsPanel.tsx`, the `job_*` cases in
`web/lib/activity-renderer.ts`, `web/scripts/check-tenant-scoping.mjs`
(adding `jobs`), and `web/scripts/job-visibility-test.cjs`.

- [ ] 5.1 `job-queries.ts`, every query filtered by `tenant_id`:
  - `nextRitual(tenantId, kind)`: per project, the pending or running job,
    or `{waiting: "Sprint N"}` when a proposal is pending;
  - `recentJobs(tenantId, 20)`, with dead jobs pinned (C7).
- [ ] 5.2 Crew page: tenants read 5.1. The founder keeps
      `describeScheduleFor` from #205. Remove the tenant "not scheduled for
      this workspace" copy.
- [ ] 5.3 `JobsPanel`: status chip, kind, project, run_at relative time,
      attempts/max, outcome, and expandable `last_error` (500 characters).
- [ ] 5.4 Activity feed: render `job_retrying` and `job_dead` like
      `ritual_missed`.
- [ ] 5.5 Add `jobs` to `SCOPED_TABLES`.
- [ ] 5.6 `web/scripts/job-visibility-test.cjs`:
  - next run comes from the pending job;
  - "running now";
  - "waiting on your approval of Sprint N";
  - a dead job is pinned with its error;
  - the founder still uses the JSON;
  - the scoping check flags an unscoped `jobs` query.

## Chunk 6 — WS6: Runner and cutover (last; after Chunks 2–4 are merged)

Owns `.github/workflows/**`, `src/minions/scheduled/workflow_schedules.json`,
`src/minions/scheduled/ritual_schedules.json`, and
`tests/test_workflow_schedules.py`.

- [ ] 6.1 `dispatcher.yml`:
  - `schedule: '*/5 * * * *'` plus `workflow_dispatch`;
  - `minions worker --once --max-seconds 1200` via `_cron-shared.yml` with
    `run_when_cron_disabled: true`;
  - no concurrency group;
  - a header comment naming the v2 always-on worker option.
- [ ] 6.2 Remove the `schedule:` from `tenant_execute_approved.yml`; keep
      manual dispatch for rollback.
- [ ] 6.3 JSON descriptors: drop `tenant_execute_backstop`, add
      `dispatcher` (audience `tenants`, label "Job runner"). Drift tests
      stay green.
- [ ] 6.4 Leave `weekly.yml` and `scrum.yml` untouched: in this repo they
      never served tenants (`MINIONS_DISABLE_CRON`), and the founder's run
      from the org repo.
- [ ] 6.5 Merge per § Cutover.

## Chunk 7 — Acceptance run (the first-user bar)

Owner: the epic owner, with the implementer of Chunk 3. Record results on
#212.

- [ ] 7.1 Create a fresh **paid-plan** tenant (or a free one with a raised
      `sandbox_budget_usd`) with one GitHub project. Set both cadences to 1
      by SQL.
- [ ] 7.2 Complete onboarding.
  - Expect: two jobs due now, a wake run within about 1 minute, a planning
    proposal in HQ within about 10 minutes, and the scrum recorded.
- [ ] 7.3 Crew page.
  - Expect: next planning shows "waiting on your approval of Sprint 1";
    next scrum shows about +1 h. These must match the `jobs` rows.
- [ ] 7.4 Approve the proposal.
  - Expect: one `execute_approved` job, a wake, and a draft PR within about
    15 minutes; the card leaves Approved.
- [ ] 7.5 Spend.
  - Expect: `cost_log` rows under the new tenant for both planning and the
    engineer run, and the HQ spend gauge moves.
- [ ] 7.6 Next planning.
  - Expect: due one hour after the approval; it runs and Sprint 2 appears.
- [ ] 7.7 Broken job: insert an `execute_approved` job for the tenant with
      `payload = {"force_error": "acceptance test"}`. Honouring
      `force_error` is test-only behaviour in the worker, active only when
      `MINIONS_ALLOW_FORCED_JOB_ERRORS=1` is set for the run.
  - Expect: `job_retrying` twice, then `job_dead`, within about 45 minutes.
  - Expect: the Jobs panel shows it pinned, with the error, and the
    operator is notified.
- [ ] 7.8 Zero manual dispatches for the whole run (check the Actions run
      list: only `dispatcher` runs).
- [ ] 7.9 Migrate acme-labs: set its cadence, confirm its pending
      proposals block planning, and confirm that HQ shows the truth.

## Cutover

1. **When Chunk 4 merges.** Set `MINIONS_DISPATCH_VIA_ACTIONS=1` in Vercel
   production *before* deploying. Approvals and onboarding then keep using
   the old dispatches, and jobs accumulate harmlessly.
2. **Chunk 6.** Merge it, then confirm the first `dispatcher` runs are
   green and drain the accumulated jobs (they no-op on decisions already
   executed).
3. **Switch.** Unset `MINIONS_DISPATCH_VIA_ACTIONS` in Vercel and redeploy.
   From here the queue plus the wake is the only path.
4. **Rollback.** Set the flag back to 1 and revert the Chunk 6 PR. The
   hourly backstop returns.
