# Onboarding v2: one flow that sets a project up completely

Owner decision (Dec 17, 2026), redesign Phase 1. Onboarding SHALL end with every choice
the crew needs already made and stored: the repos, where the data is kept, the team, and
what the crew may do alone. It SHALL be resumable at the step the owner left, and it SHALL
start the onboarding analysis (`dossier-at-onboarding`) as soon as it completes.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| R1: GitHub App, repo pick, project cap | `StepRepos` + `lib/github-app.ts`; cap enforced twice | Kept as is |
| Resumable | `tenant_onboarding.step` is monotonic (#392); payload merges per step | A step's answers are not prefilled on return; the steps after `repos` hold no per-project state |
| R3: storage shown as a choice | Neon Postgres, chosen by the deployment | Never shown; no stored choice |
| R5: team chosen at onboarding | `buildManifest` never sets a team | No step |
| R10: permissions set at onboarding | `project_settings` (Phase 0) with a Settings section after onboarding | Nothing asked during onboarding; the derived default applies |
| Analysis at onboarding | `POST /api/onboard/dossier` writes the Q&A as a draft and queues planning + scrum | No analysis; planning starts before anything reads the repo |

## What changes

1. **Steps.** `repos` → `projects` → `storage` → `team` → `permissions` → `about` →
   `complete`. `projects` is today's manifest step. `about` is today's dossier Q&A, now
   optional, plus the vision and up to 4 sprint goals (`ten-sprint-plan` stores them).
2. **Resumable.** Each step saves its answers per project in the onboarding payload as it
   is submitted. Returning to `/onboard` opens the furthest step with its saved answers
   filled in. Going back to an earlier step is allowed and never loses later answers.
3. **Storage (R3).** One choice is offered and pre-selected: "Minions' database". The
   screen says only what is true: "Stored in Minions' database, encrypted at rest by our
   database provider." Bring-your-own S3 is listed as not available yet, with no date. The
   choice is stored in a new `storage` section of `project_settings` and shown in the
   Settings section.
4. **Team (R5).** The owner picks Lean or Full per project. The step ships with
   `team-presets`, which makes the preset provision the crew. Until then the step is not
   shown, so no choice is stored that does nothing.
5. **Permissions (R10).** The same three merge choices and two sprint plan choices as the
   Settings section, with the same wording. "Never merge without me" is pre-selected.
   Choosing a crew merge option is the consent, as in Settings. Saved through
   `saveSettings` with the owner as `updated_by`.
6. **Completion.** One server action marks onboarding complete and queues one
   `dossier_analysis` job per new project. Sprint planning no longer starts from
   onboarding directly: the analysis queues it when it finishes or gives up
   (`dossier-at-onboarding`).
7. **Add Project** (after onboarding) walks the same per-project steps for the new repo.

## Out of scope

- Bring-your-own storage (R2, `byo-storage`, Phase 5).
- The team preset's effect on the crew (`team-presets`).
- The vision overlay after onboarding (`ten-sprint-plan`).

## Impact

- Web: `lib/onboarding.ts` (steps, ranks, per-project payload), `/onboard` page and new
  step components, `/api/onboard/*` routes, Add Project page.
- `project_settings` gains a `storage` section (model, generated schema, wording, drift
  test). No migration: settings are JSONB.
- The `tenant_onboarding.step` CASE ranking in SQL is rewritten for the new steps; existing
  rows on `manifest` or `dossier` map to `projects` and `about`.
