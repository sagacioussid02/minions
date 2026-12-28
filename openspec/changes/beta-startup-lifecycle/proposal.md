# Beta startup lifecycle

Owner request (Dec 28, 2026), from issue #720 and its architecture review. This is the first
of two changes: it fixes the **ordering and recovery** of a new project's start. The richer
evidence, scoring and retrieval come second, in `beta-project-intelligence`, once this one
holds.

Lifecycle for a newly enrolled project: **Beta → Alpha (#721) → Sprint 0 → Sprint 1, 2, …**
Beta is the existing dossier analysis, run as a named phase. Nothing new scans the repo.

## Why

Checked against `main` at `8104812` (Dec 27–28, 2026):

| Gap | Where | Effect |
|---|---|---|
| Two IDs for one tenant | `decisions.tenant_id` is uuid; `sprint_close_terminal` / `sprint_close_receipts` store text | No sprint read as closed and no planning release matched until #719 (Dec 27) |
| Two places for one fact | the console writes `decisions.resolved_at` (column); Python reads the payload | Console-approved sprints got a window from their creation time; quantumanic Sprint 13 was judged 36 minutes after approval |
| Slug vs display name | jobs keyed by `tenant_projects.project`, decisions by `manifest.name` | AaaG / aaag close jobs repeated until #710 |
| Scrum ignores the start gate | `scheduler.materialize_jobs` schedules `SCRUM` outside `planning_blocker` | A project can hold a scrum before its analysis lands |
| Bootstrap starts every project | `bootstrap_tenant` (`__main__.py`) loops the tenant's `tenant_projects` | Add Project on the Actions fallback can kick a sibling already mid-sprint |
| Failure falls through to planning | `dossiers/analysis.finish` calls `queue_next` on budget and grounding failures (tests expect it) | A failed analysis is indistinguishable from a finished one downstream |
| Citations can pass on the working tree | `crews/discoverer._check_citation` accepts `(root / path).exists()` and falls back to the live file for line counts | A claim about the pinned commit can verify against files that are not in it |
| Grant vs public read | the dossier worker clones publicly when the installation token fails | A public repo reads as authorized after the grant is revoked |

The onboarding/backstop key split (`dossier_analysis_key(..., onboarding=True)`) is
deliberate and does not by itself duplicate work: `_ensure` coalesces on any active job of
the kind for the project. The real duplication risk is the slug/name mismatch above.

## What changes

0. **One identity, one source of truth (first, before any new table).**
   - Every new table stores `tenant_id` as `uuid` and `project_id` as `uuid`. Python and TS
     compare through one helper (`sprint_key` style, as in #719), never raw driver values.
   - A field that has a column is read from the column. The payload copy is a cache the
     writer keeps in step, or is dropped. The console's approve path and the Python store
     agree on `resolved_at` (the pending window fix).
   - The approval-time fix shipped separately (#725) so sprint semantics are not tied to
     this feature.
1. **A startup record per project generation** (`project_startup`): tenant, project ID,
   provider repository ID, generation, phase (`beta` / `alpha` / `done`), status
   (`awaiting_completion`, `queued`, `running`, `verified`, `partial`, `blocked`, `failed`,
   `superseded`), attempt token, lease expiry, baseline reference, reason, retry time and
   successor receipt. Jobs stay in `jobs`.
2. **One readiness gate and a phase/action matrix**, enforced where work is scheduled and
   again where it executes: planning, scrum, initiative, judgment dispatch, war-room replan,
   the execute sweep and decision filing. Safety observation always runs. Only projects
   explicitly marked legacy keep today's path; a missing marker waits.
3. **Explicit outcomes.** The analysis finish branches on enrollment: an enrolled project
   records `verified`, `partial`, `blocked` or `failed` and hands off to Alpha only as the
   table in the design allows. Legacy projects keep `queue_next`.
4. **One committed hand-off.** The outcome, the baseline reference and the one Alpha intent
   commit together; reconciliation replays a missing enqueue and never creates a second Alpha.
   Dossier publication is fenced behind the committed outcome and a repo-grant check.
   A versioned hand-off contract and an Alpha job kind exist before enrollment is enabled.
5. **Three small fixes that ride along:** `bootstrap_tenant` takes the one new project;
   citations verify only against Git objects at the pinned SHA; a failed token marks the
   analysis `blocked` (grant) for an enrolled project instead of cloning publicly.

## Out of scope

- Evidence records, the maturity rubric and role retrieval (`beta-project-intelligence`).
- Alpha's own work (#721) beyond receiving one hand-off.
- Changing cadence, launch mode or the delivery floor. Beta and Alpha consume no sprint
  number, launch slot or floor.
- Moving existing projects onto the new path. They opt in by an explicit refresh later.
