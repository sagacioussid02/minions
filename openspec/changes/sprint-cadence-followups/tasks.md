# Tasks

Nothing starts until the owner approves. Dependencies first: the T4/#548
dispatch guard and the #779 receipt consumer. Owner decisions 1 and 2
default to deny.

- [ ] 1 Logical windows: identity, frozen anchor and cadence version, start records, missed windows (T13), fenced start and close (D1)
- [ ] 2 Terminal receipt at window end releases the next window; immutable KPI snapshot (D2, D4b)
- [ ] 3 Speculative draft with cutoff; atomic reconciliation and versioned delta; supersede on material change; proposal lifetime (D3)
- [ ] 4 Partial start behind an explicit per-project owner setting with the per-item checks (D3b)
- [ ] 5 Carry-over references written in the close transaction; T11 handoff only once a started Sprint exists and the old claim is terminal, atomic with T4; fulfilled references never re-run (D4)
- [ ] 5b KPI snapshot at close: bounded sprint-window inputs, definitions frozen at start, seven row states, floor result whole, per-seat ownership pinned at cutoff with blockers, appended dispositions (D4b)
- [ ] 5c Typed KPI responses keyed to window/snapshot/definition; reconcile `kpis.steering.kpi_violations`; planned/executed/verified effect tracked separately (D4b)
- [ ] 6 Retro and KPI snapshot into the next draft; K-5 applied only on cited and verified items (D5)
- [ ] 7 Replies as receipt projections through the live #779 consumer and a durable outbox (D6)
- [ ] 8 Typed merge and separately authorized ready; tighten the asked-head match (D7)
- [ ] 9 Acceptance fixtures (D8)
