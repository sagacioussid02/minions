# Tasks

Each task is one draft PR from `main`, never stacked.

- [ ] **0. Measure.** Run one launch rehearsal on a throwaway repo owned by
  the operator; record spend per sprint, including Actions minutes; set the
  `launch_budget_usd` default from it.
- [ ] **1. Lanes.** `lane` on work items, `lane_sweeps` store, `lane_state`
  read model, Home lane display (working, queued, idle with reason). No
  behaviour change.
- [ ] **2. Per-lane capacity.** Per-lane in-flight caps, backlog groomer,
  security collector.
- [ ] **3. Stage.** `classify_stage`, onboarding evidence and owner override.
- [ ] **4. Launch mode.** Plan sizes, ordered waves, cadence 24h/48h/48h,
  open-PR and in-flight caps, replacement of the #229 gate during launch.
- [ ] **5. Launch budget.** `launch_budget_usd`, per-sprint caps, 70%
  warning, owner prompt to raise. Check which rituals exist and add the
  sprint-close summary if retro and demo do not.
- [ ] **6. Autonomy.** Crew review quorum on the head SHA, auto-merge for low
  and medium risk, conflict resolution, `autonomous_action` ledger, owner
  notification per step, pause control, `MINIONS_AUTONOMY` kill switch.
- [ ] **7. Launch progress UI.** "Launch sprint N of 3", review queue order,
  "Done without you".

Acceptance for every task: tests, tenant scoping check, the web gates for
UI changes, dry run by default for anything that spends money.
