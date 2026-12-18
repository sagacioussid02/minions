# Tasks: engineer conflicts

- [x] **0. Spec.** (shared Phase 3 spec PR)
- [x] **1. The analysis.** `conflicts/analyze.py` over GitHub compare data; tests from fixtures.
- [x] **2. Resolved or escalated, never bare.** The owner sweep posts the analysis on both
  paths; `needs_owner` files the question via `ask`; the run records it; acceptance tests
  (resolved → verified again; unresolvable → question with the analysis).
