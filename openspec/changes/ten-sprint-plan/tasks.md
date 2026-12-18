# Tasks: Ten-sprint plan and sprint goals

One PR per task, each based on `main`. Commit titles start with
`[redesign] ten-sprint-plan <n>:`. No migration.

- [ ] **1. Intent.** `Intent` and `SprintGoal` in `settings/model.py`; date check; schema,
  wording and drift test; history paths; `intent` change kind in `settings-input`; the
  dropping of planned sprints' goals.
- [ ] **2. Intent overlay.** From the project card on HQ and the project page; the next 4
  sprint numbers; saves via `/api/settings`; onboarding's about step shows the same fields.
- [ ] **3. Direction inputs.** Intent and accepted dossier in `DirectionInputs`; the two PO
  rules; grounding check for monetization and personal-use assumptions.
- [ ] **4. Direction phase 2 and triggers** (`project-direction` task 7). Worker handler for
  `direction_session`; the four triggers; never two pending; phase 2 revise, assumptions,
  `roadmap` decision, one email; direction questions skip PO judgment. Dry run by default.
- [ ] **5. Direction page** (`project-direction` task 8). Status, vision, goals, milestones,
  assumptions, transcript, questions; approve, edit, re-plan, reject.
- [ ] **6. Settle the sprint goal.** `settle_goal`; `sprint_goal` question kind with
  default and deadline; the three-seat meeting at the deadline; transcript stored.
- [ ] **7. Planning uses the settled goal.** `goal_source` and `milestone` on the plan;
  owner text kept verbatim; high-risk items dropped when unconfirmed; direction in use
  (approved, else proposed). Sprint board chip for the source.
