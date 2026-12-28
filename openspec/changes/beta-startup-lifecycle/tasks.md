# Tasks: Beta startup lifecycle

One PR per task, each based on `main`. Commit titles start with `beta-startup <n>:`.
Enrollment stays **off** until task 7. The approval-time source-of-truth fix shipped
separately as #725.

- [ ] **1. Identity and enrollment.** Additive migrations: `tenant_projects.project_id`
  (backfilled, unique per tenant), `startup_mode`, `current_generation`; RLS, grants and the
  web tenant-scoping guard. `project_ref` adapter for slug/name stores; name collision refused.
  Shared key helpers with a cross-language test. Populated-data migration test.
- [ ] **2. Startup record and operation.** `project_startup` and `startup_operations` (3-file
  store pattern); project + marker + generation in one transaction in `createProject`;
  backstop off for enrolled projects; concurrent real-Postgres test of onboarding vs
  reconcile (B1, B10).
- [ ] **3. Gate and phase/action matrix.** `startup_gate` at scheduling and execution:
  planning, scrum, initiative scheduling and filing, judgment dispatch, war-room replan, the
  execute sweep, `bootstrap_tenant(project=...)`; safety observation unaffected; missing
  marker waits (B8, B10).
- [ ] **4. Outcomes, fencing and grant.** `finish` branches on enrollment; staged draft;
  outcome + baseline + Alpha intent in one transaction; `publish` intent with exact repo
  membership check and ambiguous-response reconciliation; transient token retry vs revoked
  grant; stale-token and repo-replacement fencing (B11).
- [ ] **5. Pinned citations.** `_check_citation` against Git objects only (B12 subset).
- [ ] **6. Hand-off contract.** `startup_handoff`, `JobKind.ALPHA` with a fake consumer
  behind the flag; blocked hand-off visible on HQ; empty-repo direction path.
- [ ] **7. Enablement gate.** Version-compatibility check (worker, web, schema); enable for
  disposable projects only after tasks 1–6, usable intelligence and #721's real hand-off and
  close path pass; demo: two completions while the scheduler runs, worker stopped after
  commit, resume — one Beta, one Alpha, Sprint 0 untouched.
