# Tasks

- [x] Decided by Sidd (Dec 31 11:26 MST, relayed by Muse): `provider_accepted` alone counts as PROVEN in Phase 1, labelled as provider acceptance; the challenge link still ships.
- [ ] P1. Consent files the test request in the same write (`web/lib/autonomy.ts`). No backfill.
- [ ] P2. Add the route store (tenant, project id, channel, recipient, generation) with the four states. Use the 3-file store pattern plus a migration; the migration number needs Sidd's yes.
- [ ] P3. Record `run_test` as `provider_accepted`. Add the authenticated one-time challenge link for `owner_confirmed`.
- [ ] P4. Add per-route sequence numbers. Narrow self-heal in `act.py` to the same route at the current generation.
- [ ] P5. Add one Needs-You item per project per generation, with send-test inline.
- [ ] P6. Gate 11 reads the route state.
- [ ] Add tests for every scenario in the spec: consent revoked at the same moment, an old success after a new failure, a config change mid-test, the same name in another tenant, an expired or reused challenge, a duplicate worker, a failed persistence write.
- [ ] P7. Durable sequence before send, deduplicated claims, an authenticated one-time challenge bound to notice, sequence, owner, recipient and generation, and invalidation on authority, provider or credential, config or project-id change.
- [ ] P8. Consent and the test request in one transaction on canonical project id; all gate-11 readers on one route snapshot; shadow, compare, then a per-route cutover with re-test. The migration and activation each need Sidd's yes.
- [ ] Deferred, a separate spec that needs Sidd's yes: Phase 2 degraded-mode merges.
