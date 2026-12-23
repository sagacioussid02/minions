# Design: engineer conflicts

## D1. The analysis

`analyze_conflict(files, pr_commits, base_commits) -> ConflictAnalysis`, pure. Inputs come
from GitHub: the conflicted paths (the branch updater's preview), `compare(base...head)` for the
PR's commits and `compare(merge_base...base)` for main's, each with the files it touched.

- **What:** the conflicted files.
- **Why:** per file, the base commits that touched it (subject, short sha) and the PR commits
  that touched it.
- **What resolving solves:** "The PR can merge again, keeping <the PR's change> on top of
  <main's change>", in those commits' words.

Capped at 8 files and 5 commits per side per file.

## D2. Resolved, then verified

After the updater pushes a resolution, the sweep comments the analysis under "Merged `main`
into this PR". The new head restarts review (existing) and gets a new verification
(engineer-loop D1). The PR's run records a `conflict_resolved` event with the analysis.

## D3. Escalated with the analysis

`needs_owner` files `ask(question="This PR conflicts with main and the crew could not resolve
it safely. Resolve it yourself, or close it?", why=<what+why>, default="The PR stays open and
does not merge; the Product Owner decides at the deadline whether to close it", blocks=pr:<url>,
context=<full analysis>)`, and the PR comment carries the same analysis.
