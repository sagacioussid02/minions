# Project settings: permissions are data

Owner decision (Dec 17, 2026), redesign Phase 0. What the crew may do alone, what needs the
owner's approval, and what is forbidden SHALL be stored per project, shown to the owner,
editable, and checked by every crew action before it acts. The difference between "the crew
merged this" and "the crew asked me" must be a stored setting, never a code path. Every
project uses the same gate, the founder's included.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| Merge permission per project | Tenant path: `autonomy/gates.evaluate` (risk low or medium, protected paths, CI, reviewers on the head SHA, hold label, freeze, consent, notifier proof, daily cap). Consent fields on the manifest (`autonomy_consented_at`, 30-day expiry, pause) | The founder path (`pr_review_loop` with `allow_merge=True`) merges any crew-approved PR with green CI and skips the risk gate. Two paths with different rules |
| Settings the owner can see and edit | Tenant manifests in `tenant_projects.manifest` (JSONB), edited by a few web actions | The founder's projects come from YAML and have no `tenant_projects` row, so the console can't show or edit their settings. No single page shows a project's permissions |
| Which plans need approval | Sprint proposals are Decisions the owner approves; `auto_approve` / `never_auto_approve` rules on the manifest for issues | Scattered across manifest fields; not shown together; not explained in the owner's words |
| A setting every action reads | Each subsystem reads its own manifest field | No one `may(...)` check, so a new crew action can forget to ask |

## What changes

1. **A `project_settings` record** per project, for tenants and the founder alike, stored
   in its own table. Edits are versioned: each one records who changed what, when, from
   which value to which.
2. **A typed settings schema.** This change defines the permissions section:
   - **Merges:**
     - `owner_only`: "Never merge without me"
     - `crew_low`: "The crew merges low-risk PRs"
     - `crew_low_medium`: "The crew merges low- and medium-risk PRs"

     High risk always goes to the owner.
   - **Plans:** sprint plans need the owner's approval, or run when they stay within the
     policy. The project direction always needs the owner's approval.
   - **Issues the crew files:** the existing auto-approve and never-auto-approve rules,
     shown in plain words.

   Later changes add their own sections: storage (`onboarding-v2`), team preset
   (`team-presets`), vision and sprint goals (`ten-sprint-plan`).
3. **One check, `may(project, action, context)`.** It returns allowed or refused, the
   reason, and the setting it came from. Both merge paths use it, with the 11 existing gates
   underneath. Sprint plan approval uses it too. A refusal is recorded on the run
   (`run-records`) as a `policy` failure that names the setting.
4. **A Settings section on the project page.** Each permission is shown in the owner's
   words and edited there. A change applies to the next action; no deploy is needed. The
   platform-wide switch (`MINIONS_AUTONOMY`) stays above every project setting as the
   operator's kill switch, and the page says when it is off.
5. **Migration that keeps today's behaviour,** with one deliberate exception:
   - A tenant project with autonomy consent becomes `crew_low_medium`. Without consent it
     becomes `owner_only`.
   - A founder project becomes `crew_low_medium`. Its high-risk PRs, which the founder path
     merges today, will go to the owner. This is the one intended change: no project merges
     high risk on its own.

## Out of scope

- The onboarding step that asks for these settings (`onboarding-v2`).
- The org repo's copy of the review loop. It gets the same gate in a follow-up port.

## Impact

- New migration (`project_settings`, `project_settings_changes`).
- New `src/minions/settings/` package with the 3-file store pattern.
- Touches: `pr_review_loop`, `autonomy/review.py`, `autonomy/act.py`, the approval flow for
  sprint proposals, and the manifest consent fields (now written through settings).
- Web: a Settings section on `/hq/projects/[slug]`, server actions to edit it, and a
  generated settings schema for the web with a drift test.
