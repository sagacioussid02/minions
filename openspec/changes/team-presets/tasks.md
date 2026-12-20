# Tasks: Team presets

One PR per task, each based on `main`. Commit titles start with
`[redesign] team-presets <n>:`. No migration.

- [x] **1. Seat model.**
  - `Team` in `settings/model.py`.
  - `src/minions/team/seats.py`: presets, seat table, `seats`, `workspace_seats`,
    `seat_of`, `acting_role`.
  - `Role.UI_HEALTHCHECKER`.
  - Generated `team-presets.json` and `role-teams.json`, with drift tests.
  - Wording, history paths, the `team` change kind in `settings-input`.
- [x] **2. Runtime roster.**
  - `Manifest.crew_team` from `project_settings` (tenants in the same query; founder
    projects by one query).
  - `build_project_agents`, `project_role_slots` and `seats_for` follow the team when set.
  - `build_named_agent` builds the stand-in; planning synthesis, the goal record and PR
    reviewer seats follow it.
  - Retired engineer seats get no new work.
- [x] **3. Console roster.**
  - `roster.ts` built from the generated seats and each project's team (D4 for projects
    without one).
  - `listActiveAgents` and `queries-asof` map activity to seats.
  - Shared seats shown once.
  - Site Sentry's activity under the UI Healthchecker seat when the team has it.
- [x] **4. Team panel and overlay.** Project page panel (seats, shared marks, preset,
  former crew); overlay with preset cards, engineers stepper and toggles; saves through
  `/api/settings`.
- [x] **5. Hello.**
  - `crew_hello` rows written when a team change saves.
  - Feed rendering of the intro.
  - `Meet your crew` keyed by the newest hello it showed.
- [x] **6. Onboarding team step.** `ENABLED_STEPS` and the add-project flow add `team`;
  per-project cards, Lean preselected. Like the storage step, the team step's own route
  (`/api/onboard/team`) stores each team in settings at once and the hellos follow.
  Closes the `onboarding-v2` "team step" task.
