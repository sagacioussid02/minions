# Tasks: Beta project intelligence

Starts after `beta-startup-lifecycle` tasks 1–4 merge. One PR per task, each based on
`main`. Commit titles start with `beta-intel <n>:`. Enrollment stays off throughout.

- [ ] **1. Records.** Additive `project_intelligence_*` migrations linked to the 0045
  starting snapshot (untouched); composite tenant/project keys, RLS, grants, tenant-scoping
  guard; populated-data migration test against old readers (B4).
- [ ] **2. Versions and current pointer.** Per-source observed times, disposition,
  conditional promotion, partial-per-domain rule, append-only adjudication (B5, B13).
- [ ] **3. Collection.** Collectors for every #720 D2 domain with recorded bounds; source
  statements vs corroborated facts; GitHub issues, PRs, checks, deployments; findings
  artifact for Alpha (B2, B3).
- [ ] **4. Rubric.** Predicates and fixtures per dimension; scores stored with rubric
  version and supporting IDs; `unknown` / `n/a` / `0`; CLI and empty-repo cases (B3).
- [ ] **5. Budget and isolation.** Reservation per startup operation against the ledger;
  web tenant predicates and strict deny; scoped caches and cursors; sensitivity filtering;
  malicious-evidence and ambiguous-provider tests (B4, B7, B14).
- [ ] **6. Scoped read and every consumer.** `intelligence.query`; run-start pinning for
  crew context, planner repo profile, initiative reader, goal meeting, direction, HQ and web
  agent chat; run vs latest revision on HQ; all-roles and mid-refresh tests (B6, B13).
- [ ] **7. Live acceptance.** A disposable signup through Beta to a cited scorecard read by
  every role, and the Alpha hand-off; then #720 B1–B14 and the matching #721 scenarios
  before new users (B9).
