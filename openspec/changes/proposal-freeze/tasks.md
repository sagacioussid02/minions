# Tasks

- [ ] S0. Read the two observed ids (SELECT only): the column and payload digests, summary, diff_or_plan and rationale, and the field each surface read. Name the cause. Post the result before building.
- [ ] R1. Add the snapshot, its digest and revision at mint. A migration, if needed, needs Sidd's yes on its number.
- [ ] R2. Enforce write-once while pending in `save` (also for a null stored value), `mark_pending`, the `expire_pending` patch, web mutations and the JSON store. Log and refuse.
- [ ] R3. Point Home, Decisions, Sprint, the executor and the lifecycle sweep at the snapshot by id and revision.
- [ ] R4. Make approval a CAS bound to revision and digest, with the web approve and reject paths carrying both.
- [ ] R5. Make replan and #827 supersession mint a new id or revision; approvals of the old one refuse.
- [ ] Tests on the real store (JSON and native Postgres), both readers, approve and the executor: every scenario in the spec.
