# Tasks

- [ ] **Decision for Sidd:** does `provider_accepted` alone count as PROVEN, or only `owner_confirmed`? Claude's lean: `provider_accepted` counts, with the challenge link added (design.md, Open decision).
- [ ] P1. Consent files the test request in the same write (`web/lib/autonomy.ts`). No backfill.
- [ ] P2. Add the route store (tenant, project id, channel, recipient, generation) with the four states. Use the 3-file store pattern plus a migration; the migration number needs Sidd's yes.
- [ ] P3. Record `run_test` as `provider_accepted`. Add the authenticated one-time challenge link for `owner_confirmed`.
- [ ] P4. Add per-route sequence numbers. Narrow self-heal in `act.py` to the same route at the current generation.
- [ ] P5. Add one Needs-You item per project per generation, with send-test inline.
- [ ] P6. Gate 11 reads the route state.
- [ ] Add tests for every scenario in the spec: consent revoked at the same moment, an old success after a new failure, a config change mid-test, the same name in another tenant, an expired or reused challenge, a duplicate worker, a failed persistence write.
- [ ] Deferred, a separate spec that needs Sidd's yes: Phase 2 degraded-mode merges.
