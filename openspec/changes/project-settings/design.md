# Project settings: design

## D1. Storage

```sql
project_settings(
  tenant_id uuid NOT NULL, project text NOT NULL,
  version   int  NOT NULL,
  settings  jsonb NOT NULL,          -- validated by ProjectSettings (extra=forbid per section)
  updated_at timestamptz NOT NULL, updated_by text NOT NULL,   -- user id or "migration"
  PRIMARY KEY (tenant_id, project)
)
project_settings_changes(
  id bigserial PK, tenant_id uuid NOT NULL, project text NOT NULL,
  version int NOT NULL, at timestamptz NOT NULL, by text NOT NULL,
  path text NOT NULL,                -- "permissions.merge"
  before jsonb, after jsonb
)
```

- RLS, grants and SCOPED_TABLES follow the existing pattern. The tenant is always passed
  explicitly. Founder rows use `MINIONS_FOUNDER_TENANT_ID`.
- Updates are compare-and-set on `version`. A stale edit is refused with "changed by
  someone else, reload".
- A missing row is never read as "allowed". `may()` treats it as `owner_only` and the page
  says "Not set up yet".

## D2. Schema (`src/minions/settings/model.py`)

```python
class Permissions(BaseModel):          # extra="forbid"
    merge: Literal["owner_only", "crew_low", "crew_low_medium"] = "owner_only"
    sprint_plans: Literal["owner_approves", "within_policy"] = "owner_approves"
    direction: Literal["owner_approves"] = "owner_approves"     # fixed in v1, shown
    issues: IssuePolicy                 # today's auto_approve / never_auto_approve, typed
    consent: Consent | None             # consented_at, expires_at (30 days), paused

class ProjectSettings(BaseModel):
    permissions: Permissions
    # Added by later changes: storage, team, vision. Each is an optional section, so
    # older rows stay valid.
```

- The JSON schema is generated to `web/lib/generated/project-settings.schema.json` with a
  drift test, the same approach as `role-teams.json`.
- Owner-facing wording for every value lives in one place, `settings/wording.py`, generated
  to the web, so the email, the page and the crew context use the same words.

## D3. `may()`

```python
def may(settings: ProjectSettings | None, action: Action, ctx: ActionContext) -> Permit
Permit(allowed: bool, reason: str, setting: str, needs: Literal["owner", "none"])
```

| Action | Rule |
|---|---|
| `merge_pr` | `merge` setting vs the effective risk (planner risk raised by the existing `risk_floor`). High → owner. Consent must be active for `crew_*`; expired or paused → owner, reason says so. Then `gates.evaluate` (all 11 gates) must pass |
| `run_sprint_plan` | `owner_approves` → owner; `within_policy` → no approval when the plan has no feature items and stays within the budget |
| `file_issue` | the existing issue policy, unchanged in behaviour |
| `approve_direction` | always owner |

- `may()` is pure. The caller loads the settings through the store factory, so a test can
  drive every row of this table without a database.
- **Both merge paths call it.**
  - `pr_review_loop`'s merge block (the founder `allow_merge=True` path) calls `may()`
    with the effective risk computed the way the risk gate computes it (planner risk
    raised by `risk_floor`; unreadable files count as high). It keeps its existing
    conditions (crew approved, CI green, owner not required). It does not run all
    eleven gates: several read inputs the founder path does not have (notifier,
    consent, daily cap), and a real merge treats an unread gate as blocking, so the
    full set would stop every founder merge, not just high-risk ones.
  - `autonomy/review.py` runs the gates as before, then adds a twelfth gate,
    `settings`, from `may()` with the gates' effective risk. A refusal (or settings
    that cannot be read) leaves the PR for the owner and shows in the ledger.
- A project with no saved row uses the settings the backfill (D6) would write for it
  (`settings/derive.py`), and every reason says "settings not saved yet". This never
  allows more than the manifest's consent already did; for founder projects it stops
  high-risk merges. `may(None, ...)` on its own still reads as the strictest settings.
- A refusal hands the PR to the owner (`owner_must_merge`, a PR comment) and is written
  to the PR's `merge` run as a `policy` failure:
  `{"step": "merge.permit", "summary": "Merges: low risk only; this pull request is medium risk"}`.

## D4. Consent

Today's consent rules stay. Choosing `crew_low` or `crew_low_medium` on the Settings page
is the consent: it records `consented_at` and starts the 30-day period.
- On expiry, the effective permission is `owner_only` until the owner renews with one
  click. The page shows "Renew: expired".
- Pause stays a one-click toggle.
- The manifest consent fields are migrated into settings. Existing readers move to
  `settings.permissions.consent`.

## D5. UI (`/hq/projects/[slug]`, Settings section)

- **Merges:** three radio choices in the owner's words. Under them: "High-risk PRs always
  come to you", the consent state and its expiry, and a pause toggle.
- **Sprint plans:** "I approve every sprint plan" or "Run plans that stay within policy;
  I approve features."
- **Direction:** "I approve the project direction" (shown, not editable in v1).
- **Issues the crew files:** today's rules in plain words, editable.
- **History:** the last 10 changes: who, what, when.
- **Banner** when `MINIONS_AUTONOMY` is off: "Autonomous merges are off across Minions
  right now; your setting applies when they are on."
- Only the workspace owner can edit. Server actions validate against the same schema.

## D6. Migration

A one-time backfill command, `minions settings backfill [--no-dry-run]`, prints what it
would write and writes only with `--no-dry-run`:

| Project | merge | consent | sprint_plans |
|---|---|---|---|
| Tenant, consent active | `crew_low_medium` | copied | `owner_approves` |
| Tenant, consent none / expired / paused | `owner_only` | copied | `owner_approves` |
| Founder (YAML) | `crew_low_medium` | granted at migration, `updated_by = "migration"` | `owner_approves` |
| Issue rules | copied from the manifest | | |

For founder projects this is stricter than today: high-risk PRs stop merging on their own.
The PR description and the backfill output both say so.
