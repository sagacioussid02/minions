# Tasks

- [x] S0 starter (Muse, Jan 1 02:37Z): on 43120d44 and d66b3276 the column and payload plan digests agree, and the summary is generic.
- [ ] S0. At the next observed mutation, capture the goal as each surface rendered it, the stored plan's goal field and the digests from the same read, the build and deployment that served each surface, and whether Home took the task title. Name the cause and post it before building.
- [ ] R1. Add the snapshot, its digest and revision at mint. A migration, if needed, needs Sidd's yes on its number.
- [ ] R2. Enforce write-once while pending in `save` (also for a null stored value), `mark_pending`, the `expire_pending` patch, web mutations and the JSON store. Log and refuse.
- [ ] R3. Point Home, Decisions, Sprint, the executor and the lifecycle sweep at the snapshot by id and revision.
- [ ] R4. Make approval a CAS bound to revision and digest on every approval path (the generic HQ route, the CLI and approval service, any authorized auto-approval). The executor verifies the accepted snapshot and its approval link.
- [ ] R4b. Shadow-compare legacy rows; on disagreement, a new scoped ask. Historical rows stay immutable.
- [ ] R5. Keep #827's withdrawal-only supersession as a pending-only retire, with no mint; the next scheduled run plans. Make an explicit replacement replan retire and mint atomically. In both, approvals of the retired ask refuse and approval-first wins over retirement.
- [ ] Tests on the real store (JSON and native Postgres), both readers, approve and the executor: every scenario in the spec.
