# Engineer learning (R17)

## Why

Review outcomes are recorded as learning facts, but they are filed under the Principal
Engineer and say only that a PR was approved or blocked. Nothing tracks, per engineer seat,
what reviewers keep asking for, and nothing carries that into the seat's next PR.

## What changes

- Every review on a PR is captured for the PR's engineer seat, tagged with themes
  (tests, edge cases, error handling, naming, docs, types, scope, security, performance,
  dependencies) by a deterministic classifier.
- A theme raised on two or more of the seat's last five reviewed PRs becomes a guidance line
  ("Your last 3 PRs were asked to add tests for edge cases: include them up front."), read by
  that seat's engineer prompt.
- Inspectable: `minions engineer guidance <seat>` and a "From your reviews" panel on the
  engineer's roster page, with a before/after count per theme.
