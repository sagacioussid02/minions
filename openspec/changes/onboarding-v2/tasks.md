# Tasks: Onboarding v2

One PR per task, each based on `main`. Commit titles start with `[redesign] onboarding-v2 <n>:`.

- [x] **1. Steps, ranks and resume.** `lib/onboarding.ts`: new steps, `RANK`, legacy
  mapping, SQL CASE generated from `RANK`, per-project payload writes (`jsonb_set`),
  `nextStep()` with the team step off. Step bar with view-only back navigation; prefill
  from the payload. Existing `StepManifest`/`StepDossier` renamed to `projects`/`about`.
  Tests: ranks, legacy rows, resume, back navigation keeps `step`.
- [x] **2. Storage section and step.** `Storage` in `settings/model.py`, `derived_settings`
  and backfill set it, schema and wording regenerated, drift test. `StepStorage` and its
  route (save via `saveSettings`). Settings section shows storage read-only with the same
  wording.
- [x] **3. Permissions step.** `StepPermissions` with the generated wording; route parses
  with `settings-input` and applies with `applyChange`; "Never merge without me"
  pre-selected. Test: same choice in onboarding and Settings gives identical settings.
- [x] **4. About step and completion.** Q&A optional; vision and sprint goal fields
  (shown once `ten-sprint-plan` task 1 is in, hidden before). `POST /api/onboard/complete`
  enqueues `dossier_analysis` (depends on `dossier-at-onboarding` task 1); scheduler
  backstop for projects with no dossier and no analysis job.
- [x] **5. Add Project.** The per-project steps for a repo added after onboarding; the same
  routes; completion enqueues its analysis.
- [x] **Later (with `team-presets`).** Turn the team step on (team-presets task 6).
