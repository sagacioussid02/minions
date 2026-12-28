# Design: Beta startup lifecycle

Source: issue #720 (D1, D6, D7, B1, B8, B10, B11) and the Dec 28 review of it. Numbering
here is local (S-n) and points back to the issue's labels.

## S-0. Identity and one source of truth

The weekend of Dec 26–27 had three bugs of one kind: the same fact held two ways.

- Tenant ID as `uuid` in `decisions` and as `text` in the close tables (#719).
- Approval time in the `decisions.resolved_at` column (console) and in the payload (Python).
- Project as a slug in `jobs` and as the manifest name in `decisions` (#710).

Rules for every table and job this change adds:

- `tenant_id uuid`, `project_id uuid` (new, immutable, bound at project creation to the
  `tenant_projects` row and the provider's numeric repository ID). Slug and display name are
  lookup aliases only.
- Keys are built by one function per language (`startup_key(tenant, project_id,
  generation)`), with a cross-language test that the TS and Python keys are equal.
- Where a value is a column it is read from the column. The approve path (`web/lib/
  mutations.ts`) and the Python decision store agree on `resolved_at`; the payload copy is
  written in the same statement or not read.
- Installation ID is a grant to revalidate at each phase boundary, never part of identity.

## S-1. The startup record

`project_startup`, keyed by `(tenant_id, project_id, generation)`:

| Field | Meaning |
|---|---|
| `phase` | `beta`, `alpha`, `done` |
| `status` | `awaiting_completion`, `queued`, `running`, `verified`, `partial`, `blocked`, `failed`, `superseded` |
| `repo_id`, `repo_sha` | provider repository ID; the analyzed SHA, or `empty` for a repo with no commits |
| `attempt_token`, `lease_until` | the current claim; a result is accepted only with the live token |
| `baseline_ref` | the dossier draft (this change) or baseline ID (`beta-project-intelligence`) |
| `reason`, `retry_at` | why it stopped, and when it may try again |
| `successor_receipt` | the Alpha intent written with the outcome |

- Created as `awaiting_completion` when the project row is created, so a long onboarding
  wizard cannot trip the one-hour dossier backstop.
- Onboarding completion moves it to `queued` and enqueues the analysis with the generation's
  key. A duplicate completion returns the same operation. Add Project touches only its own row.
- A repository replacement starts a new generation and marks the old one `superseded`.
- A failed lookup of the record is an error, never read as "legacy project".

## S-2. One gate

`startup_gate(tenant, project) -> Allow | Wait(reason) | Legacy`:

- **Legacy** when the project has no startup record: today's behaviour, unchanged.
- **Wait** while any generation is not `done`.
- **Allow** once Alpha's completion receipt is recorded.

Callers: `scheduler.materialize_jobs` for `WEEKLY_PLANNING` **and** `SCRUM`; the planning and
scrum job handlers (a job queued before the gate closed re-checks); `run_weekly_planning`
direct calls; `bootstrap_tenant`. A deferred ritual does not advance its recurrence and
consumes no sprint number, launch slot or floor. Safety monitoring (site sentry, incidents,
merge watch) is never gated.

## S-3. Outcomes and the hand-off to Alpha

The analysis `finish` branches on `startup_gate(...) is not Legacy`.

| Beta outcome | Next |
|---|---|
| `verified` | Alpha intent with the pinned baseline |
| `partial`, identity and SHA trustworthy | Alpha intent limited to read-only verification of the named gaps |
| empty repository | `blocked` with "empty repository"; no invented SHA, no automatic first commit |
| grant invalid, identity ambiguous, budget exhausted, terminal grounding failure | `blocked` or `failed` with reason and resume condition; **no planning fallback** |
| machinery error, not final attempt | job retries within its limits; status stays `running` |
| dry run, stale token, superseded generation | nothing promoted, published or handed off |

The outcome row, `baseline_ref` and the Alpha intent commit in one transaction. If the
store's connection cannot also insert the Alpha job, the scheduler reconciles the durable
intent into a job on its next pass. A replay finds the receipt and does nothing.

## S-4. The ride-along fixes

- `bootstrap_tenant(tenant_id, project=...)`: the onboarding fallback passes the one new
  project; with no project it keeps today's all-projects behaviour for legacy callers only.
- `_check_citation`: verify path and line range against the Git object at `commit_sha`
  (`git cat-file`); a file present only on disk, a missing object or a dirty checkout fails.
- Dossier worker: when the installation token fails for an enrolled project, record
  `blocked` (grant) instead of a public clone. Legacy keeps the public fallback.

## Migration and rollout

- One migration adds `project_startup` and `tenant_projects.project_id uuid` (backfilled).
- Behind a per-project flag, enrolled only at creation. Existing projects stay Legacy.
- Rollback pauses new enrollment and leaves in-flight rows for recovery; it never releases a
  blocked project into weekly planning silently.
