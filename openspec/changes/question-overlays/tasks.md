# Tasks: question overlays

- [x] **0. Spec.** Proposal, design, spec, tasks; REDESIGN.md status.
- [ ] **1. One way to ask.** `questions/ask.py` with `owner_question`; `QuestionRecord.blocks`
  and `blocks_of`; the six filers move to it with a real why and default; the test that finds
  any other owner `QuestionRecord(`.
- [ ] **2. Only the named work waits.** The execute and PR loops check `blocks`; the
  acceptance tests (unrelated decision runs; unrelated PR is reviewed; owner-only merge is
  never crew-merged).
- [ ] **3. The overlay.** `GET /api/questions/waiting`; `QuestionOverlay` in the HQ layout;
  answer, go with the default, not now; tests.
