# Tasks: Beta project intelligence

Starts after `beta-startup-lifecycle` tasks 1–4 merge. One PR per task, each based on
`main`. Commit titles start with `beta-intel <n>:`.

- [ ] **1. Records.** `project_baselines` and `project_facts` migrations, 3-file store
  pattern, redaction, tenant/project isolation tests (B4).
- [ ] **2. Collection.** Discoverer readings mapped to facts with recorded bounds; GitHub
  issues, PRs, checks and deployments as observed facts at the pinned SHA (B2, B5).
- [ ] **3. Rubric v1.** Deterministic scoring for identity, repo profile, build/test
  evidence, goals and roster; `unknown` / `n/a` / `0`; fixtures for misleading README,
  unrelated citation and skipped scans (B3).
- [ ] **4. Scoped read.** `intelligence.query`; `crew_context.build` reads through it; HQ
  renders the same revision with a drift test (B6, B13).
- [ ] **5. Selection.** `current_baseline` replaces dossier status as the crew's source;
  contested facts; declined publication keeps verified facts (B13).
- [ ] **6. Live acceptance.** A disposable signup through Beta to a cited scorecard read by
  three roles, and the Alpha hand-off (B9).
