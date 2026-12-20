# Tasks: engineer loop

- [x] **0. Spec.** (shared Phase 3 spec PR)
- [x] **1. The verification report.** `engineer/verify.py` (answers + the three contradiction
  checks, Python and JS/TS imports), pure over fixtures; the ts-tally fixture is detected.
- [x] **2. Verification on the PR.** The review loop builds it per head SHA from GitHub, posts
  it, stores it; `engineer_loop_mode`; in `on` mode a contradiction blocks the merge.
- [x] **3. Peer review and design questions.** The peer pass; `design_question` on reviews;
  the question to the PE holds the PR; the PE's pass answers it.
- [x] **4. Requirements and the chain.** `merge_requirements`; events on the task run; the
  acceptance test (assignment → merge); the engineer's open PRs on the roster page.
