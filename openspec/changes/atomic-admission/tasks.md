# Tasks: Atomic admission (#166)

No implementation starts until this spec has the 3-way green flag
(Claude ready, Dot no open probes, Muse verified). One PR per task,
based on `main`. Consent, cap values, cadence, crons, merge gates and
settings stay as they are. Paid concurrency is not enabled by any
task here: enforcement replaces today's checks bound-for-bound, and
any widening of who may spend, or how much, is a separate approval.

- [ ] **0. Spec.** This change. Claude gates (Config B), Muse
  reviews, Dot red-teams. Spec only; no implementation authorized by
  the merge.
- [ ] **1. Migration: attempt key and bound vector on `budget_holds`.**
  Attempt-key column with a per-tenant unique index; a payload column
  for the bound vector and the pinned windows. **[Sidd: the migration
  number is yours to approve before this task starts.]** Medium risk.
- [ ] **2. The bounds registry (A7).** The five bounds from the
  design's table as one definition both runtimes read: cap source,
  window rule, committed rule per bound. Includes the two corrections
  — the global bound counts every surface, the operator bound counts
  chat spend. No cap value changes. Medium risk.
- [ ] **3. `committed` for every bound.** Extend
  `budget_holds.committed` / `committed_in` from one project and
  window to a per-bound computation (project, tenant incl. untagged
  rows, operator cohort, global), each in one statement. Fixtures
  prove the per-bound figure equals the Python rule on the same
  ledger, including superseded estimates and verified-lineage
  negative rows. Medium risk.
- [ ] **4. `admit` in shadow mode (A1, A2, A3).** One transaction:
  scope locks in the fixed order (global, operator, tenant, project),
  per-bound committed, one hold with attempt key, conservative size
  and bound vector — computed and recorded, while the existing paths
  still decide. Shadow disagreements are logged with both verdicts.
  A scope on the JSON hold store is refused by name. Medium-high
  risk.
- [ ] **5. Adversarial verification on real Postgres.** The fixture
  set under "Fixtures" below, run against native Postgres (not
  PGlite): parallel admissions racing each bound, both runtimes
  racing the global bound, midpoint and cross-midnight windows,
  crash-after-dispatch, fallback under one hold, attempt-key replay.
  No task after this one starts until these pass. Medium risk.
- [ ] **6. Enforce for web chat (A5).** The chat route admits under
  the durable message claim before dispatch; the fallback consumes
  the same hold; the cost row goes through the one writer with the
  hold id, and a failed write marks the hold `unknown`. The #835
  429/503 answers are unchanged. **[Sidd: the enforcement flip for
  the chat surface is yours to approve.]** Medium-high risk.
- [ ] **7. Enforce for crew calls (A1).** `reserved()` and its
  callers move to the one admission; `budget.evaluate()`'s separately
  read bounds (sandbox lifetime, launch share, operator pause) stop
  being separate decisions for admitted calls. **[Sidd: the
  enforcement flip for the crew surface is yours to approve.]**
  Medium-high risk.
- [ ] **8. The unknown-hold operator surface (A4).** A listing of
  live `unknown` holds, oldest first, with bound vectors and the
  release-with-reason action (`minions budget release` reaches the
  same holds). No auto-release, no expiry job. Low risk.
- [ ] **9. #752 hand-off note.** Record in the Crew Room change that
  R-3's admission prerequisite is met by tasks 6–7 being live and
  clean. R-3 itself stays dark; switching it on is #752's own gate,
  not this change's. Low risk.

## Fixtures every implementation PR keeps green

- two admissions racing one project bound on real Postgres: exactly
  one hold, one refusal naming the bound;
- two projects of one operator racing the operator bound: exactly
  one admission, although both project bounds had headroom;
- a Python admission and a web admission racing the global bound:
  exactly one, and the global figure counts both surfaces;
- an admission whose size is below the conservative floor is raised
  to the floor; a fallback dispatch charges inside the same hold;
- a cost row above the reserved amount is written in full, counts
  immediately, and flags the hold as overrun;
- the same attempt key admitted twice returns one hold; the same key
  with a different scope or smaller size is refused;
- settle and release replayed return the original receipt; a release
  with a different reason is refused;
- a crash after dispatch leaves an `unknown` hold counting in full,
  with no expiry path able to zero it;
- an admission pinned at 23:59:59 UTC settles into its own window
  after midnight, and a straddling admission checks every bound
  against the one pinned instant;
- a bound that cannot be read refuses the admission and writes
  nothing; a malformed aggregate keeps the #835 503 behaviour;
- with the admission store unreachable, paid calls fail closed and
  nonbillable work — reads, planning, the room timeline — proceeds;
- a scope still on the JSON hold store is refused by name, never
  admitted approximately.
