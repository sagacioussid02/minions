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
  lookup aliases only. `project_id` is unique per tenant; every new table carries
  `(tenant_id, project_id)` with a foreign key to it.
- Existing stores keyed by slug or display name keep working through one adapter,
  `project_ref(tenant, slug_or_name) -> project_id`, used by every new reader. Rename keeps
  `project_id`; a name collision inside a tenant is refused at creation. Old decisions and jobs
  are not rewritten; the adapter resolves them.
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

- Created as `awaiting_completion` in the **same transaction** as the project row and an
  enrollment marker (`tenant_projects.startup_mode = 'enrolled' | 'legacy'`), so a long
  onboarding wizard cannot trip the one-hour dossier backstop and a missing startup row can
  never read as legacy. `createProject` (an upsert on slug today) writes all three or none.
- `tenant_projects.current_generation` points at the one live generation. Only it gates;
  `superseded` rows are history and never block.
- For enrolled projects the generic dossier backstop is off. Onboarding and reconciliation
  share one durable operation (`startup_operations`, unique on tenant, project ID, generation
  and phase) and one receipt, so two triggers can never both insert, even with different
  dedupe keys and interleaved reads. Lifetime uniqueness comes from that row, not from the
  active-job index.
- Onboarding completion moves it to `queued` and enqueues the analysis with the generation's
  key. A duplicate completion returns the same operation. Add Project touches only its own row.
- A repository replacement starts a new generation, marks the old one `superseded`, and
  fences the old generation's queued jobs and writes (their attempt tokens stop validating).
  Reinstalling the same repository revalidates the grant without a new paid generation.
- A failed lookup of the record is an error, never read as "legacy project".

## S-2. One gate

`startup_gate(tenant, project_id) -> Allow | Wait(reason) | Legacy`:

- **Legacy** only when `startup_mode = 'legacy'` is recorded. A missing marker, a missing
  current generation or a failed read is **Wait** with a visible reason, never Legacy.
- **Wait** while the current generation's phase is not `done`.
- **Allow** once Alpha's completion receipt is recorded for the current generation.

### Phase/action matrix

The gate is enforced where work is **scheduled** and again where it **executes or has a side
effect** (job handlers, decision filing, the engineer, GitHub writes):

| Action | Beta | Alpha | done / Legacy |
|---|---|---|---|
| Dossier analysis (discovery) | yes | targeted re-read only | as today |
| Dossier publication | only under its own authorized intent (S-3) | same | as today |
| Safety observation (site sentry, incidents, merge watch, PR review **observation**) | yes | yes | yes |
| Remediation those observers would start | held, visible | held unless an Alpha order | as today |
| Weekly planning, scrum, goal meeting, direction | no | no | yes |
| Initiative (scheduling and filing) | no | no | yes |
| Judgment-driven dispatch, war-room replan | no | no | yes |
| `execute_approved` for this project | no | only phase-bound Alpha orders through normal controls | yes |

The execute sweep, which walks every tenant project, skips a gated project by name and logs
it; siblings are untouched. A decision approved before Beta began is held, not executed.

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

The claim is **one committed outcome per operation and deduplicated effects**, not
exactly-once external calls: a provider call is retried only when its result is known not to
have landed, or reconciled by its receipt.

Empty repository: record a truthful no-commit baseline (`repo_sha = empty`) and hand Alpha a
read-only direction discussion (#720 D7, #721); bootstrap writes stay separately authorized.

### Fencing publication and external effects

Today `run_dossier_analysis` saves the draft and may open the dossier PR **before** `finish`,
so rejecting a stale result afterwards cannot undo an opened PR. For enrolled projects:

- the draft is staged (not visible, not published) until the live attempt conditionally
  commits the outcome with its attempt token;
- publication runs afterwards under a durable, authorized `publish` intent that rechecks
  repository, installation, generation and attempt immediately before the GitHub write, and
  reconciles an uncertain response by looking up the branch/PR before retrying;
- a token is not a grant: before any external side effect, check the exact numeric
  repository is in the installation's repositories and its identity (rename, replacement)
  matches the generation. A transient token failure retries with bounded backoff and resumes;
  a revoked or mismatched grant is `blocked` (grant).

### Alpha hand-off contract

Before enrollment is enabled:

- `startup_handoff` row: version, type (`alpha.v1`), tenant, project ID, generation, baseline
  reference, SHA or `empty`, verified domains, gaps, correlation ID; consumer acknowledges by
  writing its receipt.
- A new `JobKind.ALPHA` and handler. Until #721 lands, a **fake Alpha consumer** behind the
  disabled flag acknowledges and records `done` in tests only.
- A blocked hand-off is visible on HQ with its reason; it is never read as readiness. No real
  user is enrolled while any consumer is missing.

## S-4. The ride-along fixes

- `bootstrap_tenant(tenant_id, project=...)`: the onboarding fallback passes the one new
  project; with no project it keeps today's all-projects behaviour for legacy callers only.
- `_check_citation`: verify path and line range against the Git object at `commit_sha`
  (`git cat-file`); a file present only on disk, a missing object or a dirty checkout fails.
- Dossier worker: when the installation token fails for an enrolled project, record
  `blocked` (grant) instead of a public clone. Legacy keeps the public fallback.

## Migration and rollout

- Additive migrations only: `tenant_projects.project_id uuid` (backfilled, unique per
  tenant), `startup_mode`, `current_generation`; new `project_startup`, `startup_operations`,
  `startup_handoff`. RLS and grants on each new table; the web's tenant-scoping guard covers
  them. Tested against populated data and old readers.
- Enrollment is off by default. Build and test the whole lifecycle with a fake Alpha
  consumer; enable for disposable projects only after lifecycle tasks 1–6, usable
  intelligence (`beta-project-intelligence`) and #721's real hand-off and close path pass, and
  only when the worker, web and schema versions in use all support it.
- Rollback pauses new enrollment and leaves in-flight rows for recovery; it never releases a
  blocked project into weekly planning silently.
