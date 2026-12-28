# Tasks: Beta startup lifecycle

One PR per task, each based on `main`. Commit titles start with `beta-startup <n>:`.

- [ ] **1. Identity and source of truth.** Shared key helpers (Python + TS, cross-language
  test); approve path and decision store agree on `resolved_at`; `tenant_projects.project_id`
  migration with backfill. Tests for the three weekend bugs as regressions.
- [ ] **2. Startup record.** `project_startup` migration and the 3-file store pattern;
  creation at project insert as `awaiting_completion`; completion moves to `queued` and
  enqueues with the generation key (B1, B10).
- [ ] **3. One gate.** `startup_gate`; scheduler planning **and** scrum, job handlers, direct
  calls, `bootstrap_tenant(project=...)`; legacy path unchanged (B8, B10).
- [ ] **4. Outcomes and hand-off.** `finish` branches on enrollment; outcome + baseline +
  Alpha intent in one transaction; scheduler reconciles the intent; stale-token rejection
  (B11).
- [ ] **5. Pinned citations and grant check.** `_check_citation` against Git objects; token
  failure marks `blocked` for enrolled projects (B12 subset).
- [ ] **6. Demo on a disposable project.** Complete onboarding twice while the scheduler runs,
  stop the worker after commit, resume: one Beta, one Alpha intent, Sprint 0 untouched.
