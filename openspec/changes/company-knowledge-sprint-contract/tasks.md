# Tasks: Company Knowledge + Sprint Contract

One PR per task, each based on `main`, titles start with `knowledge <n>:`.
Each PR is held for Dot's probes on its current head and Muse's verification
before merge. Enrollment, consent, caps, cadence, crons and settings stay as
they are throughout.

- [ ] **0. Spec.** This change. Low risk.
- [ ] **1. Refresh function.** `intelligence/refresh.py`, legacy identity
  (K-1), GitHub and owner inputs, conditional promotion, fingerprint skip, kill
  switch; `minions intelligence refresh <project> [--no-dry-run]` and
  `minions intelligence show <project>`. Tests: no-op, unreadable source, race,
  switched off, legacy identity unchanged, JSON mode skip, cross-tenant
  isolation. Medium risk: no production writes until task 2.
- [ ] **2. Triggers in production.** Refresh after new merges on the existing
  `progress_summary` job (no new job kind, no constraint change); the inline
  refresh before planning lands with task 3. Needs the owner's confirmation of
  the K-2 default before the first production run. Check: every onboarded
  project with a merge has a current baseline and the tables are no longer
  empty. Medium risk.
- [ ] **3. Planner reads the pinned baseline (shadow).** Inline refresh before
  planning, pin, the role-ranked prompt section, `evidence_facts`, citation
  validation, `knowledge` on the decision, drift at close. Check: the next
  go-tally plan cites baseline fact ids. Medium risk.
- [ ] **4. Retro and lessons.** K-4; first check the ritual-kind and
  source-type constraints; an `ALTER` on an existing table goes to the owner.
  Medium risk.
- [ ] **5. Lesson use and decay.** K-5 stamps, `evidence_lessons`, decay, HQ
  counts. Low risk.
- [ ] **6. Sprint contract (shadow).** K-6 category answers, cited N/A,
  `flag_mechanism` fact, measured-only cost items, merged vs released, recorded
  capacity target. No gate. Medium risk.
- [ ] **7. Outcome contracts.** K-7 check kinds on #747 evidence. Medium risk.
- [ ] **8. Gates (owner's yes first).** Citations and the contract as planning
  gates; any floor or cap change. High risk: these change how sprints are
  planned and approved.
- [ ] **9. Live acceptance.** Two consecutive new sprints planned from a pinned
  baseline with cited orders and a retro whose lessons are read and applied, on
  go-tally and ts-tally, and on a disposable realistic repo compared with a
  strong model given the same repo, goal, budget and time (Dot's
  differentiation test).

## Negative fixtures every PR keeps green

Duplicate or no-op refresh; stale pin across a mid-run refresh; foreign fact id;
cross-tenant read; unreadable source recorded as a gap; lost worker mid-refresh
re-runs idempotently; concurrent promotion; refresh switched off; owner-held
sprint unchanged; unknown cost never shown as savings; rename-only item flagged;
N/A without a reason flagged.
