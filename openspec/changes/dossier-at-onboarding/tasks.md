# Tasks: Dossier at onboarding

One PR per task, each based on `main`. Commit titles start with
`[redesign] dossier-at-onboarding <n>:`.

- [x] **0. Migration.** `0048_phase1.sql`: `jobs_kind_check` gains `dossier_analysis`.
- [x] **1. Job and handler.** `JobKind.DOSSIER_ANALYSIS`, dedupe key, worker handler that
  runs today's discoverer, stores the draft and queues D6; run record steps;
  machinery-first retries; scheduler backstop for projects with no dossier. Dry run by
  default for the CLI path (`minions dossier analyze <project>`).
- [x] **2. Working agreement readers.** `dossiers/agreements.py`: the five readers,
  `WorkingAgreement`, fixtures for each (feature-branch deploys, protected main,
  CONTRIBUTING rules, no signals).
- [x] **3. v2 sections and citations.** New sections and order, prompts, the branching
  section fed by the agreements, citation kinds and their verification, "(inferred)"
  rendering, `crew_version` v2, v1 dossiers still read.
- [x] **4. Open, then ask.** `DecisionType.DOSSIER_MERGE`; PR on `minions/dossier`; the
  decision on open; `merge_dossier_pr` with its three checks; decline closes and keeps;
  head change re-asks; refresh updates the open PR. Tests for each scenario.
- [x] **5. Accepted dossier.** `accepted_dossier()` (merged or kept, else latest verified)
  used by planning, the digest and the direction inputs.
- [ ] **6. Web.** Project page: dossier sections with citations, its PR and decision
  state, analysis run link. Decision page for `dossier_merge`.
