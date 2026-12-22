# Execution-path inventory — One Source of Truth, PR 4 (precondition B3)

*Built from deployed/scheduled configuration (workflow definitions in this
repo, the worker, web/API dispatch paths, CLI/operator paths, previews),
to be reconciled against PR 1's writer-identity observations before the
cutover gate. An inventory built from observe data alone cannot discover
old binaries that emit no telemetry — that is why this document starts
from configuration, and why every entry point below names the **positive
execution receipt** the gate must capture for it: PR 1's
`writer_identity entry=… fleet=… db=… expectation=…` startup line in that
fleet's own logs (plus, for job execution, the job row's writer stamps
and `claimed_by`). "Zero fallback events" is not evidence for an entry
point that never ran; each one is exercised on schedule or by an
authorized test before enforcement.*

**Classes.** *Producer* = inserts jobs / dispatch requests / projection
rows, never executes crew work. *Claimant* = claims and executes jobs or
approved decisions. *Both* = produces and executes in one process.

**Deployed processes, defined explicitly (B3):** every GitHub Actions
workflow run in either repo; the always-on tenant worker; the HQ web app
(production **and preview** deployments — previews share the API/write
surface); every `minions` CLI invocation, including operator-run ones;
and operator scripts under `scripts/`. All of them pass the same startup
assertion (observe today; enforce when `MINIONS_ENFORCE_SOURCE_OF_TRUTH=1`
is set by the gate) and stamp their writes (PR 1).

## The canonical path (D4)

| Entry point | Trigger / cadence | Class | Domain | Cutover state |
|---|---|---|---|---|
| Tenant worker (`minions worker`) | always-on host process | **Both** — materialize (produce) + claim/execute | tenant jobs, all tenants | **The sole tenant claimant.** Replaceable processes; claim is idempotent (dedupe keys, `FOR UPDATE SKIP LOCKED`, heartbeat 60 s, stale after 15 min, reap returns or kills). Readiness gate: refuses a non-durable (in-memory) job store today; under enforcement it also refuses an unverified identity at startup. |
| Scheduler materialize (inside the worker pass; also `minions` scheduler entry points) | per worker pass | Producer | tenant jobs | Stays: arrivals are preserved in the canonical queue even when the executing half is fenced (`MINIONS_EXECUTION_ROLE=enqueue-only`). |

## Tenant-domain claimants to fence at the gate

| Entry point | Trigger / cadence | Class | Domain | Cutover action |
|---|---|---|---|---|
| `tenant_execute_approved.yml` → `minions` tenant execute sweep | workflow_dispatch (web, on approval) + hourly schedule | Claimant | tenant execute_approved + PR sync | Fence with `MINIONS_EXECUTION_ROLE=enqueue-only` on this fleet (mechanism built in PR 4: the sweep records the fence per tenant and executes nothing; PR sync, a projection, still runs). The worker path above becomes the only executor of tenant decisions. |
| `tenant_bootstrap.yml` → `minions bootstrap-tenant` | workflow_dispatch (web, on onboarding) | Claimant (one tenant, one pass) | tenant planning/scrum at onboarding | Keep as a dispatched one-shot *through* the queue at the gate, or fence like the sweep; today it executes planning directly for the bootstrapped tenant only. Decision recorded in the cutoff receipt. |

## Founder-domain fleets

This repo is the public mirror: its scheduled founder crons are disabled
here (`MINIONS_DISABLE_CRON=true` repo variable, see `_cron-shared.yml`).
The **live** founder fleet is the org repo's copies of these workflows —
out of this repo's tree, inventoried here by name and reconciled at the
gate against PR 1's fleet stamps (e.g. `actions:minions-org`). Per design
Phase 2, the founder fleet remains the founder's executor, under the
proven database and stamps; it is not replaced by the tenant worker.

| Workflow (both repos) | Cadence (UTC) | Class | Notes |
|---|---|---|---|
| `weekly.yml` | dispatch (driven by dispatcher) | Claimant | founder weekly planning |
| `daily.yml` | Mon/Thu 10:00 | Claimant | founder daily monitor |
| `scrum.yml` | Wed 14:00 | Claimant | founder scrum |
| `friday.yml` | Fri 16:00 | Claimant | founder Friday digest |
| `monthly.yml` | first Mon 09:00 | Claimant | portfolio review |
| `execute_approved.yml` | Mon/Wed/Fri 12:15 | Claimant | founder decision execution |
| `execute_expedited.yml` | Mon/Wed/Fri 11:00 | Claimant | founder expedited execution |
| `refine_approved.yml` | Mon/Thu 09:00 | Both | refines + queues founder work |
| `pr_review_loop.yml` | Mon/Thu 10:45 | Claimant | review/merge loop (a `merge_pull_request` call site) |
| `pr_followup.yml` | Mon/Thu 10:30 | Claimant | PR follow-up fixes |
| `pr_owner_sweep.yml` | Mon/Thu 10:00 | Producer | sweeps + queues |
| `initiative.yml` | weekdays 09:45 | Both | crew initiative triage |
| `assign_backlog_tasks.yml` | Mon/Thu 09:30 | Producer | assigns + queues |
| `agent_memory_demote.yml` | Mon 08:45 | Producer | memory maintenance writes |
| `branch_sweep.yml` | Mon 10:40 | Claimant | deletes stale crew branches (a write path) |
| `blocker_escalation.yml` | daily 07:45 | Producer | escalations/questions |
| `crew_heartbeat.yml` | Mon 13:30, Wed 17:00 | Producer | availability/scrum checks |
| `post_deploy_verify.yml` | Mon 10:00 | Producer | deploy verification samples |
| `discovery.yml` | Sun 10:00 | Producer | discovery writes |
| `project_scan.yml` | dispatch | Producer | repo scans |

## Producers and control plane

| Entry point | Trigger / cadence | Class | Notes |
|---|---|---|---|
| `dispatcher.yml` | every 5 min | Producer | triggers due workflows; runs even when crons are disabled |
| `ops_watchdog.yml` | hourly :17 | Producer | watchdog; runs even when crons are disabled |
| `site_sentry.yml` | Mon 09:00 | Producer | Site Sentry probes (health samples) |
| `site_health.yml` | Mon/Wed/Fri 10:00 | Producer | site-health probes — with the worker's `site_sentry` jobs and the web deployment webhook, one of three sample writers until PR 5 task 6 leaves one probe path per tenant |
| HQ web (Vercel, production + previews) | continuous | Producer | decision/approval writes + workflow dispatches (bootstrap, tenant execute). Never a claimant. Build stamp in the footer (PR 1) names its deployment. |
| `minions` CLI (operator invocations) | manual | Varies by command | a deployed process for enforcement purposes: the root callback runs the startup assertion for every subcommand, including hand-run ones |
| `scripts/seed_sentry_demo.py` | manual | Producer (synthetic) | fenced by PR 4 task 4 (D8): refuses the production database by identity, and requires `MINIONS_DEMO_SEED=isolated` to seed |
| `ci.yml`, `release.yml`, `welcome.yml`, `notify_test.yml` | push / release / dispatch | — | not crew entry points; no store writes to tenant data |

## Handoff protocol summary (spec PR 4 task 3, B4)

- **Ownership:** one execution path per tenant (the worker, above);
  founder domain owned by the org-repo fleet. Per-job ownership is
  recorded, not implicit: `jobs.claimed_by` + heartbeat, writer stamps
  on enqueue (PR 1), run records for execution.
- **Drain / lease expiry:** a claimant holds a job by heartbeat (60 s);
  at 15 min stale the job is reaped — returned to pending, or dead at
  max attempts — and may be reclaimed. A stale owner **cannot finalize**
  a reclaimed job: `complete`/`fail`/`heartbeat` verify the holder and
  raise `JobLostError`. Rehearsed in an isolated tenant by
  `tests/test_enforcement.py`'s takeover test before any production
  takeover.
- **Enqueue/execution split:** `MINIONS_EXECUTION_ROLE=enqueue-only`
  fences a process to producing (built in PR 4 for the worker pass and
  the tenant execute sweep; default `executor` = today's behavior).
- **Late-write rule:** a legacy write discovered after enablement
  freezes the *new* claimants too, and the gate restarts at its
  in-flight accounting step — never reconcile one side while the other
  keeps writing.
- **Reversibility:** the fence is an env setting per fleet; lifting it
  restores the prior claimant without a deploy. No overlapping owners
  at any point: a fleet is fenced before its replacement is enabled.

## Enforcement alert channel (B3)

Refusals alert on stderr plus an optional webhook
(`MINIONS_ALERT_WEBHOOK_URL`) via `minions.db.enforcement` — a channel
that never writes to Postgres, so a database that rejected a connection
cannot swallow its own rejection.
