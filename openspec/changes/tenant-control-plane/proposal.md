# Tenant control plane: Postgres job queue + worker

Epic: #212 · Design: "Minions Control Plane — Design for Parallel Implementation" (2026-12-07, approved) · Target: Dec 15 beta

This change is the implementation spec for the epic. It adopts the approved
design and adds the contract amendments in `design.md` § "Amendments". Those
amendments were found reviewing the design against `main` and production
data, and were confirmed by the owner on 2026-12-07. Where this spec and the
design PDF differ, **this spec wins**.

## Why

GitHub Actions is being used as a multi-tenant job scheduler. Nearly every
bug from first-user testing (Dec 3–6) was an orchestration gap, not crew
logic:

| Symptom | Issue | Root cause in the orchestration |
|---|---|---|
| Approval sat 6+ h unexecuted | #197 | Web → Actions dispatch is fire-and-forget; no durable record, no retry |
| HQ times matched no workflow | #201 | Schedule truth copied across YAML, two JSON files and TS |
| Tenant sweep failures invisible | #198 | Errors swallowed; nothing outside SQL shows them |
| Merged fixes never reached prod | #206, #207 | Migrations had no deploy path (patched by #208) |
| Per-tenant cadence impossible | — | Cadence lives in cron lines shared by everyone |

Correction to the design's premise: no cron serves tenants for planning or
scrum today. `sagacioussid02/minions` sets `MINIONS_DISABLE_CRON=true`, so
its scheduled workflows are skipped, and the org repo's crons load only the
founder's projects. Tenants get rituals only from the one-off
`tenant_bootstrap.yml`. The only tenant schedule in existence is the hourly
execute backstop added by #205.

## What changes

- **Jobs become data.** A `jobs` table (migration `0027_job_queue.sql`) holds
  every unit of tenant orchestration: `weekly_planning`, `scrum`,
  `execute_approved`, `pr_sync`. A job is durable from the moment it is
  inserted, retries with backoff, and ends `succeeded` or `dead`. A dead job
  is shown in HQ with its error.
- **One scheduler owns recurrence.** `materialize_jobs()` keeps exactly one
  next occurrence per (tenant, project, recurring kind) in the queue, with a
  future `run_at`. Per-tenant cadence comes from two new manifest fields.
  The worker never enqueues follow-ups.
- **One worker executes everything.** `minions worker --once` applies
  pending migrations, runs the scheduler, then claims due jobs and runs the
  existing entry points inside `tenant_scope`. It turns per-project
  `error` outcomes into job failures and writes an activity row for every
  outcome.
- **The web enqueues instead of dispatching.** Approving a decision and
  completing onboarding insert jobs in the same request, then send a
  best-effort "wake" dispatch so a worker starts at once. A failed insert is
  reported loudly. A failed wake loses nothing.
- **HQ reads the queue** for tenant next-run times and job history.
- **Actions becomes a dumb runner.** `dispatcher.yml` runs the worker every
  5 minutes. The hourly tenant execute schedule is retired. Founder
  workflows are untouched.

## What stays

- Crew code and its entry points: `run_weekly_planning`, `run_scrum`,
  `run_execute_approved` (via `run_tenant_execute_sweep`), `sync_pr_status`.
- Neon Postgres as the only state store; the HQ console; Actions for CI.
- **The founder.** v1 covers tenants only. The org repo's founder crons keep
  running as they are, and HQ keeps showing founder schedules from the
  drift-tested JSON. The founder moves onto the queue later, as a separate
  change.

## Out of scope (v1)

- Calendar-anchored cadence ("Mondays 09:00"). v1 is interval-based.
- UI for tenants to change their cadence. Test tenants are set by SQL.
- An always-on worker container. Noted as the v2 runner in `dispatcher.yml`.
- Moving `requests.yml` and the founder workflows onto the queue.

## Impact

- New: `jobs` table, `src/minions/jobs/`, `scheduled/scheduler.py`,
  `scheduled/worker.py`, `web/lib/jobs.ts`, `web/lib/job-queries.ts`,
  `dispatcher.yml`.
- Changed: `Manifest` (two fields), the approve and onboarding routes, the
  Crew page, `tenant_execute_approved.yml`, the tenant-scoping check.
- Ops: one cutover step, flipping `MINIONS_DISPATCH_VIA_ACTIONS` (see
  `tasks.md` § Cutover). No new secrets.

## Success = epic acceptance

On a fresh **paid-plan** tenant with 1-hour cadences, with zero manual
dispatches, within about 2 hours:

1. A planning job runs and its proposal appears in HQ.
2. HQ shows true next-run times.
3. Approving enqueues execution and the crew opens its draft PR.
4. Spend is recorded against the tenant.
5. A deliberately broken job retries, goes dead, and its error is readable
   in HQ.

The runbook is in `tasks.md` § Chunk 7. Use a paid-plan tenant because the
free sandbox's $2 lifetime cap can throttle an hourly-cadence tenant
mid-run.
