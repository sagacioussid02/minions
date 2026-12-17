# Project settings: tasks

One PR per task, based on `main`. Tasks 3 and 4 depend on `run-records` task 1, so that a
refusal can be recorded on the run. Until then they log the refusal only.

- [ ] **0. Migration** `project_settings`, `project_settings_changes`; RLS, grants,
  SCOPED_TABLES.
- [ ] **1. Model, store, wording** `src/minions/settings/` (model, JSON and Postgres
  stores, factory, compare-and-set updates, change history, `wording.py`). Generated JSON
  schema and wording for the web, with a drift test.
- [ ] **2. `may()`** A pure check covering merge, sprint plan, issue and direction. A
  table-driven test covers every row of design D3, including the missing-record, expired
  consent and high-risk cases.
- [ ] **3. Both merge paths** `pr_review_loop` (`allow_merge=True`) and
  `autonomy/review.py` call `may()` before `gates.evaluate`. A refusal is recorded with
  the setting. Tests: same PR, two settings, two outcomes, no other difference.
- [ ] **4. Sprint plan approval** The submit path for sprint proposals uses
  `may(run_sprint_plan)`. `owner_approves` is unchanged.
- [ ] **5. Consent moves into settings** Readers of the manifest consent fields read
  `settings.permissions.consent`. Grant, renew and pause write through the settings store.
- [ ] **6. Backfill** `minions settings backfill [--no-dry-run]` (design D6). Run it read-only
  against production first and paste the counts (no names) into the PR.
- [ ] **7. Settings section** On `/hq/projects/[slug]`: the merge, sprint plan, direction
  and issue rules; consent state; pause; history; the platform-switch banner; server
  actions validated against the schema; owner-only.
- [ ] **Follow-up (org repo)** Port the `may()` check into the org repo's review loop.
