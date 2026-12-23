# Engineer loop (R12, R13, R14, R15)

## Why

The engineer crew plans, writes code, opens a PR and has it reviewed by the Principal Engineer,
QA and (for medium and high risk) Security. Four things the brief asks for are missing:

1. **Self-verification from the pushed code (R13).** Claims are checked before the PR opens
   (claim gate, preflight, dependency guard), but nothing re-reads the PR as pushed and states,
   on the PR, why it exists, what changed, its risk, its dependencies and which gates ran with
   what result. The ts-tally failure (a PR body claims green while the tree renames a public
   export and imports modules that don't exist) could still merge if CI is thin.
2. **Peer review and design questions (R12).** Engineers don't review each other's PRs, and a
   review comment that raises a design question is answered by the engineer alone.
3. **Named merge requirements (R14, R15).** QA's "changes requested" already blocks (every
   reviewer must approve), but the requirements a merge needs (peer, QA, self-verification,
   permission) are not stated or recorded as such.
4. **One followable chain (R12).** Task, PR, review and merge runs exist and are linked, but
   nothing shows a task from assignment to merge as one story, and an engineer seat has no
   list of its open PRs.

## What changes

- `engineer/verify.py`: a verification report built from the PR's head tree, its diff, CI
  check results and the preflight record; posted on the PR and stored per head SHA.
  Contradictions (broken imports, removed exports still used, a claimed gate that did not
  pass) block the merge.
- A peer engineer review pass when the team has another engineer; a review can raise a design
  question, which goes to the Principal Engineer as a question that holds that PR.
- `merge_requirements(record)`: peer, QA, verification, permission; each one recorded on the
  task's run chain; the PR card and the engineer's page show them.
- **Shadow first.** `MINIONS_ENGINEER_LOOP`: unset runs everything and records what would
  block without blocking; `on` enforces; `off` skips the new passes. Phase 3 lands during the
  beta in shadow mode.

## Out of scope

Conflicts (`engineer-conflicts`), learning from reviews (`engineer-learning`).
