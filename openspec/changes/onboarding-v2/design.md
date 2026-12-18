# Onboarding v2: design

## D1. Steps and ranks

```ts
ONBOARDING_STEPS = ["repos", "projects", "storage", "team", "permissions", "about"]
RANK = { repos: 0, projects: 1, storage: 2, team: 3, permissions: 4, about: 5, complete: 9 }
LEGACY = { manifest: "projects", dossier: "about" }   // read-time mapping, no data migration
```

- `furthestStep` keeps #392's rule: a step only moves forward, `complete` never moves back.
  The SQL CASE in `saveOnboardingStep` is generated from `RANK` so the two cannot drift
  (a test compares them).
- `team` is skipped (rank kept) until `team-presets` turns it on; `nextStep()` returns the
  first step after the current one that is on.
- The owner may open an earlier step from the step bar. That is a view, not a step change:
  `step` stays the furthest reached.

## D2. Payload

```json
{
  "installation_id": 123,
  "repos": [{ "full_name": "…", "default_branch": "main" }],
  "projects": { "<slug>": {
      "form": { "name": "…", "budgets": {…}, "goal": "…" },
      "storage": "minions_default",
      "team": "lean",
      "permissions": { "merge": "owner_only", "sprint_plans": "owner_approves" },
      "about": { "purpose": "…", "vision": "…", "sprint_goals": ["…"] } } }
}
```

Each step writes its slice when submitted; the shallow `||` merge is replaced by a
`jsonb_set` on `projects.<slug>.<step>` so one project's answers never overwrite another's.
Prefill reads the same slice.

## D3. Where answers land

| Step | Stored on submit | Store |
|---|---|---|
| projects | `tenant_projects` row (today's `createProject`) | unchanged |
| storage | `project_settings.settings.storage = {mode: "minions_default"}` | `saveSettings` (CAS) |
| team | `project_settings.settings.team = {preset}` | `team-presets` |
| permissions | `project_settings.settings.permissions` merge + sprint plans (+ consent) | `saveSettings` via `applyChange` |
| about | Q&A → `dossier_drafts` (as today, `crew_version: onboarding-qa/v1`); vision and goals → `ten-sprint-plan` intent | |

Writing to the real stores at each step (not only at the end) means a half-finished
onboarding already has correct settings, and the Settings section shows them.

## D4. Storage section

```python
class Storage(_Strict):
    mode: Literal["minions_default"] = "minions_default"
```

The literal grows to `"s3"` in `byo-storage`. Wording (generated, as for permissions):
- `storage.minions_default`: "Stored in Minions' database, encrypted at rest by our
  database provider."
- `storage.s3_unavailable`: "Your own S3 location: not available yet."

`derived_settings` and the backfill set `minions_default`, which is what every project
uses today.

## D5. Completion

`POST /api/onboard/complete`: marks `complete`, then per new project enqueues
`dossier_analysis` with dedupe key `<tenant>:<project>:dossier_analysis:onboarding`. A
failed enqueue is reported to the owner (as today) and the scheduler's sweep picks the
project up: a project with no dossier and no `dossier_analysis` job gets one queued.
The direct `weekly_planning` + `scrum` enqueue moves to the analysis's completion
(`dossier-at-onboarding` D6).

## D6. Testing

- Rank table, legacy mapping, SQL CASE generated from the table.
- Resume: a payload with `projects.a.storage` and step `team` opens `team` with project a's
  answers; going back to `storage` does not change `step`.
- Permissions step writes the same settings as the Settings section for the same choice
  (shared `applyChange`).
- Completion enqueues exactly one analysis job per project and none for an existing one.
