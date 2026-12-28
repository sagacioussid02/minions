# Tasks: Beta project intelligence

Starts after `beta-startup-lifecycle` tasks 1–4 merge. One PR per task, each based on
`main`. Commit titles start with `beta-intel <n>:`. Enrollment stays off throughout.

- [ ] **1. Records and the starting snapshot.** Tables, store and the one-transaction snapshot commit in #733. Additive `project_intelligence_*` migrations;
  composite `(tenant, project, generation)` keys on every table including the current pointer,
  scores and adjudications; RLS, grants, tenant-scoping guard; populated-data migration test
  against old 0045 readers. Beta writes the 0045 row via `capture_from_profile` in the same
  transaction as the first baseline; fresh-signup, snapshot-failure and repo-replacement tests (B4).
- [ ] **2. Versions, refresh and history.** Complete snapshots with carried-forward facts
  and stale flags; per-source revisions; generation-scoped current pointer with conditional
  promotion on version and fingerprint; partial refresh rule; adjudication applied in the next
  version; dirty marks, debounce and one durable operation per refresh; fingerprint skip;
  first-baseline-to-now comparison on HQ (B5, B13).
- [ ] **3. Collection.** Collectors for every #720 D2 domain with recorded bounds; source
  statements vs corroborated facts; GitHub issues, PRs, checks, deployments; findings
  artifact for Alpha; partial, failed and empty-repo baselines (B2, B3).
- [ ] **4. Rubric.** Predicates and fixtures per dimension; scores stored with rubric
  version and supporting IDs; `unknown` / `n/a` / `0`; CLI and empty-repo cases (B3).
- [ ] **5. Budget and isolation.** Shared per-tenant and per-project headroom used by Beta,
  Alpha and refresh; atomic reserve before each paid call and settle after, with holds in
  their own `budget_holds` table settled in the same write as the cost row; hold on unknown
  usage, no silent expiry; one budget-check rule for the operator cap and every project;
  live holds shown with their age in HQ; tests for competing operations, same-operation parallel calls, prolonged outage and
  same-tenant wrong-project substitution;
  web tenant predicates and strict deny; scoped caches and cursors; sensitivity filtering;
  malicious-evidence and ambiguous-provider tests (B4, B7, B14).
- [ ] **6. Scoped read and every consumer.** `intelligence.query`; run-start pinning for
  crew context, planner repo profile, initiative reader, goal meeting, direction, HQ and web
  agent chat; run vs latest revision on HQ; all-roles and mid-refresh tests (B6, B13).
- [ ] **7. Live acceptance.** A disposable signup through Beta to a cited scorecard read by
  every role, and the Alpha hand-off; then #720 B1–B14 and the matching #721 scenarios
  before new users (B9).
