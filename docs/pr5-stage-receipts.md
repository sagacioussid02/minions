# PR 5 stage receipts — One Source of Truth, canonical definitions

Per the implementation spec: each stage receipt names the old binaries
validated against the new schema, and each destructive step is gated
separately at deploy time — building the machinery in this PR does not
execute it.

## Receipt 1 — Sprint reader cutover (task 2)

- **New schema:** migration 0053 (`sprints`, `sprint_revisions`,
  `sprint_transitions`, `sprint_sequences`). Additive; no existing
  table is altered.
- **Old binaries validated against the new schema:** the current
  `main` binary (Python suite at the PR base, 2500 passed) runs
  unchanged against a database with 0053 applied — nothing on the old
  path reads or writes the new tables. The new writer
  (`SprintLifecycle`) is exercised only by its tests and the backfill
  machinery in this PR; no production entry point calls it yet.
- **Writer census (sprint records):** weekly planning
  (`scheduled/weekly_planning.py`, counter bump site), scheduler
  in-flight derivation, sprint audit close (`sprint_audit/close.py`),
  launch mode (`launch/mode.py`), CLI sprint commands, and the web
  readers (`job-queries.ts`, `project-page.ts`, `settings.ts`,
  `queries.ts` payload fallback). All still read the legacy derivation
  in this PR.
- **Shadow comparison:** `sprints/shadow.py` derives the legacy view
  and the canonical view from the same captured inputs and classifies
  divergences (expected-fix / legacy-data-defect / new-code-bug). The
  §7 fixture set is covered by `tests/test_sprint_shadow.py` +
  `tests/test_sprint_lifecycle.py`. The production shadow run (real
  tenant data, captured cutoff) is part of the cutover stage, not this
  PR — it needs database access the build environment does not have.
- **Gated, NOT in this PR:** switching any reader/writer to the new
  tables; the `sprint_counters` DROP and the JSON counter store's
  removal (gate doc §8: reader/writer census + ≥1 weekly cadence of
  soak + archived counter snapshot + sign-off, in that order).

## Receipt 2 — Founder projects parity (task 7)

- **Machinery:** `founder_projects.py` — named mapping for the five
  founder projects, idempotent backfill into `tenant_projects`
  (preserving `planning_guidance`), read-only parity check.
- **Old binaries validated:** `load_active_manifests` prefers founder
  DB rows only when they exist (`prefer_founder_db_rows`); with the
  verified production state (founder tenant has **no** tenant_projects
  rows) behavior is byte-for-byte the old behavior — the Python suite
  passes unchanged, including `test_portfolio_per_tenant.py`.
- **Parity state at this PR:** NOT RUN against production (no database
  access from the build environment). The parity check must return
  zero divergences against the minions-org YAML portfolio before the
  YAML fallback is removed.
- **Gated, NOT in this PR:** running the backfill against production;
  removing the founder YAML loading path. Both wait for the parity
  receipt + the founder Phase 0 evidence Sidd deferred to
  post-implementation.

## Receipt 3 — Tenant duplicate handling + constraint (task 9)

- **Machinery:** `tenants.duplicate_tenant_groups` /
  `find_duplicate_tenants` (read-only report; earliest tenant_id wins —
  the #513 rule both readers already use), and
  `scripts/tenant_uniqueness_gate.sql` (operator script, deliberately
  NOT an auto-applied migration).
- **Old binaries validated:** web `createTenant` already provisions
  with `ON CONFLICT (clerk_user_id) DO NOTHING` + the deterministic
  re-read, so current binaries behave identically before and after the
  constraint lands; Python is read-only on tenants (PR 4) and cannot
  create a duplicate. A web source test pins the provisioning
  contract.
- **Gated, NOT in this PR:** executing the gate script (archive losers
  into `tenants_archive`, re-point tenant_projects/project_settings,
  delete loser rows, create `UNIQUE(clerk_user_id)`). Production
  duplicate state is unmeasured from here; the read-only report is
  the first step of the gate.

## Other gated exclusions in this PR

- **`sprint_counters` DROP** — see Receipt 1. Derivation + shadow
  comparison are built; the table, the JSON store, and the CLI counter
  commands all remain.
- **Founder YAML removal** — see Receipt 2.
- **Tenant uniqueness constraint** — see Receipt 3.
- **`web/lib/upcoming.ts` founder cron items** — the Home "Coming Up"
  card's founder schedule entries describe the founder's actual
  GitHub-Actions cron execution path (they also drive proposal-timeout
  enforcement semantics), not a jobs-queue display. Task 3 unified the
  jobs/rituals display (`job-queries.ts` / `upcoming-rituals.ts`); the
  Coming Up founder entries retire with the execution-path cutover,
  not this PR.
- **PR 4's enforcement flip** (`MINIONS_ENFORCE_SOURCE_OF_TRUTH`) and
  the second Vercel project's retirement remain gated on the cutover
  receipt + Sidd's Phase 0, exactly as before this PR.
