# Dossier at onboarding

Owner decision (Dec 17, 2026), redesign Phase 1. Right after a project is onboarded, the
crew SHALL read the repo and write its dossier, in which every claim cites the repo. The
dossier SHALL name the project's branching strategy and working agreements. A pull request
adding it SHALL open at once. The crew SHALL ask the owner before merging that PR and
never merge it unasked. A declined dossier stays in Minions and the crew still uses it.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| R7: analysis at onboarding | `crews/discoverer.py`: architect, devops, security and principal sections over repo readings; citations verified against the tree at a commit | Runs only from the weekly discovery sweep. Onboarding writes the owner's Q&A as a "dossier" with no repo reading |
| R7: the sections | architecture, data, infra, security, hot spots, tech debt, incidents, questions | No purpose, functional vs non-functional split, or build section. Branching strategy is barely read. "Working agreement" appears nowhere in the code |
| R7: inferences labelled | Every section must cite `path:lines` | No way to cite a commit pattern or branch protection, and no "inferred" label |
| R8: PR at once | `DOSSIER_REFRESH` decision → owner approves → `execute_approved` opens the PR | Permission is asked before the PR opens, not before it merges. Nothing merges it after approval |
| R8: declined still used | Planning reads `latest_merged` | A declined dossier is never read |

## What changes

1. **`dossier_analysis` job,** queued by onboarding completion (`onboarding-v2`) and by the
   scheduler for any project with no dossier. Recorded as a run (`run-records`); a machinery
   failure retries 3 times, then planning starts without it and the run says so.
2. **Dossier v2 sections:** purpose and context; functional areas; non-functional
   (performance, security, reliability); build; deploy and infrastructure; branching and
   working agreements. The existing hot spots, tech debt, incidents and open questions
   stay. The owner's onboarding answers are a cited source ("stated by the owner").
3. **Working agreements as records.** Each agreement has its text, its evidence and
   whether it is stated (a file says it) or inferred (a pattern shows it). Read
   deterministically from: the default branch, branch protection, the branches deploy
   workflows trigger on, the deploy config, `CONTRIBUTING.md` and PR templates, and the
   merge pattern in recent history. The model may only phrase what the readers found.
4. **Citations beyond lines.** Besides `path:lines`, a claim may cite
   `branch-protection:<branch>` or `commits:<pattern>`; the verifier checks both against
   GitHub and git history. Inferred claims render with "(inferred)".
5. **The PR opens at once, and merging asks.** A verified dossier opens one PR touching
   only the dossier path. A `dossier_merge` decision asks the owner to merge it. Approve
   merges it if the head is the approved one and only the dossier path changed. Decline
   closes the PR and marks the dossier `kept`. At most one dossier PR is open per project;
   a refresh updates it instead of opening another.
6. **The crew reads the accepted dossier:** the latest one that is `merged` or `kept`.
7. **Planning waits for the analysis, briefly.** When the analysis finishes or gives up, it
   queues the direction session (`ten-sprint-plan`) and the first planning.

## Out of scope

- The dossier in the crew's shared context bundle (`crew-context`).
- Checking a PR against the working agreements (`engineer-loop`, R13).

## Impact

- Migration: `jobs_kind_check` gains `dossier_analysis`; `dossier_drafts` statuses gain
  `kept` (a text column, no constraint today, so no change there).
- `crews/discoverer.py` (sections, readers, verifier), `models/dossier.py`,
  `dossiers/refresh.py` (open-then-ask), `scheduled/execute_approved.py` (dossier merge),
  the worker and scheduler, `DecisionType.DOSSIER_MERGE`.
- Web: the dossier on the project page with its PR state; the decision page for
  `dossier_merge`.
