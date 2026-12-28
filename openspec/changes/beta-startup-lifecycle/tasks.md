# Tasks: Beta startup lifecycle

One PR per task, each based on `main`. Commit titles start with `beta-startup <n>:`.
Enrollment stays **off** until task 7. The approval-time source-of-truth fix shipped
separately as #725 (narrow: it fills a missing payload time; reconciling historical
column/payload conflicts is a separate change).

- [x] **1. Identity and enrollment.** (#728, #734) Additive migrations: `tenant_projects.project_id`
  (backfilled, unique per tenant), `startup_mode`, `current_generation`; RLS, grants and the
  web tenant-scoping guard. `project_ref` adapter for slug/name stores; name collision refused.
  Shared key helpers with a cross-language test. Populated-data migration test.
- [ ] **2. Startup record and operation.** Record, operation and store done (#730); `createProject` transaction still to do. `project_startup` and `startup_operations` (3-file
  store pattern); project + marker + generation in one transaction in `createProject`;
  backstop off for enrolled projects; concurrent real-Postgres test of onboarding vs
  reconcile (B1, B10).
- [ ] **3. Action-aware authorization.** Decision module (#731) done; scheduler, worker and execute sweep wiring in #732; CLI crons, direct planning, bootstrap and decision filing still to do. `authorize(tenant, project_id, action, context)` at
  scheduling and execution: ordinary cadence work, initiative, judgment dispatch, war-room
  replan, the execute sweep, `bootstrap_tenant(project=...)`, decision filing; Alpha-owned
  actions bound to order receipts; merge observation vs mutation; negative tests for wrong
  generation, ordinary approval in Alpha and a fake receipt in real enrollment (B8, B10).
- [ ] **4. Outcomes, resumption, fencing and grant.** Transition table and triggers (#731) done; `finish` wiring, publication fencing and grant checks still to do. The one transition table; resumption of
  the same operation on grant restored, budget raised or operator retry; tests for crash and
  lease expiry, failed job resumed and duplicate completion; `finish` branches on enrollment; staged draft;
  outcome + baseline + Alpha intent in one transaction; `publish` intent with exact repo
  membership check and ambiguous-response reconciliation; transient token retry vs revoked
  grant; stale-token and repo-replacement fencing (B11).
- [ ] **5. Pinned citations.** `_check_citation` against Git objects only (B12 subset).
- [ ] **6. Hand-off contract.** `startup_handoff` with owner/settings revision,
  `JobKind.ALPHA`, acknowledgement vs close receipt with `proved` / `owner_held` / `partial` /
  `blocked`; fake consumer accepted only in test enrollment; blocked hand-off on HQ;
  empty-repo direction path.
- [ ] **7. Enablement gate.** Version-compatibility check (worker, web, schema); enable for
  disposable projects only after tasks 1–6, usable intelligence and #721's real hand-off and
  close path pass; demo: two completions while the scheduler runs, worker stopped after
  commit, resume — one Beta, one Alpha, Sprint 0 untouched.
