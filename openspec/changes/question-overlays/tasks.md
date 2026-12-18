# Tasks: question overlays

- [x] **0. Spec.** Proposal, design, spec, tasks; REDESIGN.md status.
- [x] **1. One way to ask.** `questions/ask.py` with `owner_question`; `QuestionRecord.blocks`
  and `blocks_of`; the six filers move to it with a real why and default; the test that finds
  any other owner `QuestionRecord(`.
- [x] **2. Only the named work waits.** The review loop holds a PR's merge while a live
  question names it; the acceptance tests (unrelated plan runs; unrelated PR merges, the
  named one does not; owner-only merge is never crew-merged).
- [ ] **3. The overlay.** `GET /api/questions/waiting`; `QuestionOverlay` in the HQ layout;
  answer, go with the default, not now; tests.
