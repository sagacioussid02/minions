# Tasks: Sprint audit

One PR per task, each based on `main`. Commit titles start with
`[redesign] sprint-audit <n>:`.

- [x] **0. Migration** `0048_phase1.sql` (shared with `dossier-at-onboarding` task 0): the table,
  RLS, grants, SCOPED_TABLES.
- [x] **1. Rules.** `sprint_audit/rules.py`: ignored paths, `meaningful`, whitespace-only
  check, trace, the verdict rules, reasons in words. Pure, with edge tests at each
  threshold and the oversold-description case.
- [x] **2. Store.** 3-file store (insert only, latest per project, by decision).
- [x] **3. Close and audit.** Generalised `is_closable`; the pass in the execute-approved
  sweep; run record; machinery retries; "next plan approved" closing.
- [ ] **4. Planning reads it.** `last_audit` in the planning context and prompt;
  `addresses_audit` with its grounding check.
- [ ] **5. Web.** `lib/sprint-audit.ts`; Sprint board chip with reasons; project page line.
