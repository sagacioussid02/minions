# Sprint audit: every sprint is checked

Owner decision (Dec 17, 2026), redesign Phase 1. When a sprint closes, the Auditor SHALL
check it. A sprint must have merged pull requests; each must make a meaningful change,
judged from its diff (paths and size), never from its description; and the work must trace
to the sprint goal. The verdict is valid, thin or invalid, with reasons. It is recorded,
shown to the owner, and read by the next sprint's planning.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| A sprint closes | `launch/close.py`: a launch sprint closes when every task is merged, cancelled or blocked, and writes one summary from task, PR and ledger facts | Only launch sprints (1 to 3) close. Other sprints are never closed; the next plan just starts |
| Judge a PR from its diff | `list_pull_request_files` (paths, additions, deletions); `progress/paths.classify_path` (code, tests, ci, docs, deps, config) | Nothing scores a PR as meaningful |
| An auditor | Code Auditor samples merged PRs for code findings (`audit/runner.py`); five auditor roles | Nothing judges a sprint as a whole |
| Planning learns from it | Planning reads prior sprint outcomes (`_run_outcome`: shipped, not shipped, in progress) | No verdict, no reasons |

## What changes

1. **Sprints close.** `launch/close.is_closable` is generalised to every sprint: it closes
   when every task has merged, been cancelled or been blocked, or when the next sprint's
   plan is approved, whichever is first.
2. **The audit is deterministic.** For each PR in the sprint: its changed files are
   classified (code, tests, ci, docs, deps, config, lock files and generated files set
   aside) and sized. A PR is meaningful when it changes code or tests beyond a small
   threshold, or when its task is docs or devops and it changes those paths. Each PR traces
   to a sprint task, and each task to the sprint goal through the plan. No PR body, title
   or comment is read.
3. **Verdict:**
   - **invalid:** no merged PRs, or none meaningful.
   - **thin:** fewer than half the planned tasks shipped a meaningful PR, or a merged PR
     traces to no task in the sprint.
   - **valid:** otherwise.

   Every reason names the PRs and the facts behind it.
4. **Recorded and shown.** One `sprint_audits` row per sprint, with a run record. The
   Sprint board and the project page show the last verdict and its reasons.
5. **Planning reads it.** The next plan gets the verdict and reasons; after a thin or
   invalid sprint, the plan must say what it does about it, or the grounding check fails.

## Out of scope

- Model judgement of PR quality (the Code Auditor keeps doing its sampled reviews).
- The Auditor as a team seat (`team-presets` makes it one shared seat).

## Impact

- Migration: `sprint_audits` (tenant scoped, RLS, unique per sprint decision).
- New `src/minions/sprint_audit/` (rules, 3-file store), close pass in
  `scheduled/execute_approved.py` next to `_close_launch_sprints`.
- `crews/planning.py` and `scheduled/weekly_planning.py` (the last verdict in the prompt and
  the grounding check).
- Web: verdict on the Sprint board and the project page, from the same row.
