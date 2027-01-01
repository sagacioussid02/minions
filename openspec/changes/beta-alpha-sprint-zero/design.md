# Design: Beta/Alpha as Sprint 0

Read against main `0f99e40b`.

## Grounding: what exists, what is new

| Piece | State today | This change |
|---|---|---|
| `src/minions/startup/identity.py` — `ProjectRef`, `startup_mode` (`legacy`/`beta`), generation | Exists. Enrollment OFF unless `MINIONS_BETA_ENROLLMENT=on`; nothing sets `startup_mode=beta` | Enrollment wiring is task 1, activation stays [OWNER] |
| `src/minions/startup/model.py` — `StartupRecord` (phase `beta`/`alpha`/`done`), `StartupOperation` (claim, lease, one committed outcome) | Exists (migrations 0063/0064) | The record **is** the Sprint 0 record; no new record type |
| `src/minions/startup/authorize.py` + `gate.py` — action-aware Allow/Hold/Legacy, cadence holds, `alpha_*` actions, `AlphaDisposition` | Exists | Kept. The no-sprint-before-done rule is stated against these actions |
| `src/minions/startup/transitions.py` — Beta outcome table, reopen triggers | Exists | Kept |
| `src/minions/startup/handoff.py` + stores — Beta→Alpha handoff with receipts | Exists | Kept; Alpha consumes it |
| `src/minions/startup/fake_alpha.py` | Test-only fake; refused outside test enrollment | Replaced for enrolled projects by the real Alpha consumer (task 6); the fake stays for tests |
| `src/minions/baseline/` — `ProjectBaseline` / `BaselineFacts` | Counts-level: languages, package/CI files, has tests/README, stage | One evidence source for the package; not extended in place |
| #753 intelligence (`project_intelligence_*`, refresh, pinned planning read) | Merged; refresh skips enrolled-before-Beta | Consumed as evidence; unchanged |
| #817 source inventory (spec merged) | Spec only | Consumed when implemented; the package reads unknown until then |
| `project_charters` | Exists (charter per project) | Linked by the package, never copied into it |
| Onboarding dossier (`dossier-at-onboarding`) | Q&A draft analysis at onboarding | Owner-knowledge source for D2; unchanged |
| Discovery package + scorecard | **Does not exist** | New (tasks 2–4) |
| Collectors: project type, deployment environments, GitHub gating | **Do not exist** | New (task 3) |
| Workflow test (dry-run e2e) | **Does not exist** | New (task 5) |
| Real Alpha: re-verification + delivery demonstration | **Does not exist** | New (tasks 6–7) |

## The Sprint 0 lifecycle

One `StartupRecord` per (tenant, project, generation). Its phases are the
Sprint 0 stages:

- **Beta** — gather evidence, assemble the discovery package, publish the
  scorecard.
- **Alpha** — independently re-verify the package, demonstrate delivery,
  close with a disposition.
- **Done** — Sprint 0 complete; Sprint 1 planning has been triggered.

A repo replacement bumps the generation, and the new generation runs its
own Sprint 0; the old generation's package is never presented as the new
one's start (the baseline model already holds this rule).

For an enrolled project, the gate holds the cadence actions
(`weekly_planning`, `scrum`, `goal_meeting`, `direction`, …) until the
record is `done`. Legacy projects get `Legacy` from the gate and run
exactly as before — Sprint 0 is opt-in by enrollment, never ambient.

## The discovery package

The package is a versioned, read-only assembly pinned to
`(project_id, generation, beta_operation_id, baseline_version)`. It is
rendered from the stores below plus structured receipts Beta records on
its operation for the sections no store holds. A re-render at the same
pin returns the same package; new evidence means a new Beta attempt and
a new pin.

| # | Section | Source | Verified by |
|---|---|---|---|
| D1 | Identity & project type (greenfield vs mature) | Repo age, history depth, release/deploy traces via the tenant's grant | Task 3 collector; Alpha re-read |
| D2 | Owner knowledge: goals, constraints, working style | Onboarding dossier + charter | Owner confirms at the charter step that already exists |
| D3 | Repo & stack inventory: languages, layout, entry points, tests | Baseline facts + #817 inventory when present | Collector receipts cite the analyzed SHA |
| D4 | CI/CD: workflows, jobs, required checks as configured | Repo workflow files + GitHub API | API read receipt |
| D5 | Deployment environments: names, where they run, how a deploy happens | Repo/CI evidence only (proposal open question 1) | Evidence links per environment; none found → unknown, never "no deployments" |
| D6 | GitHub gating: branch protection, required checks, review rules | GitHub API on the repo | API read receipt; no access → unknown with the missing permission named |
| D7 | Built vs lacking: shipped surface vs the gaps the evidence shows | D3 + issues/PRs read | Each "lacking" item cites its evidence |
| D8 | What the crew can do here: which existing gates and actions this repo supports | D4 + D6 + a dry-run probe (task 5) | Workflow-test result |
| D9 | Permissions required: what the crew lacks and what each unlock would enable | D6 + grant state | Every entry names the permission and the blocked section |
| D10 | Workflow test: the end-to-end dry run and its result | Task 5 harness | Receipt per stage (plan → order → review), nonbillable |
| D11 | Suggestions, future plan, charter | Beta synthesis over D1–D10 + the charter record | Suggestions cite sections; the charter is linked, not copied |

**Unknown is a first-class value.** A section that cannot be verified
says `unknown` and why (no access, no evidence, ambiguous). An ambiguous
project type is `unknown`, never a guess. Nothing in the package is
filled in from a model's prior about similar projects.

## Beta: gather and score

Beta's operation runs the collectors and the assembly, then publishes:

- the package at its pin, and
- the **scorecard**: one row per section — `verified` (method named:
  API read, file read at SHA, dry-run stage) or `unknown` (reason
  named). The scorecard is the Beta outcome's evidence; the existing
  transition table maps it to `verified` / `partial` / `blocked`
  unchanged. A Beta that reports all-verified on a repo it could not
  read is a failing fixture, not a success.

Beta writes the project's first baseline exactly as today (refresh
stays out of the way until then, per #753's `enrolled_before_beta`).

## Alpha: re-verify, then demonstrate

Alpha consumes the Beta→Alpha handoff. It has two halves, in order:

1. **Re-verification.** Alpha re-reads the evidence itself — fresh API
   and file reads at the current head, not Beta's receipts. A section
   whose re-read disagrees with the package is marked **contested** on
   the package (the package itself is not edited; the contest is a
   receipt on Alpha's operation). A contested section blocks `done`
   until a Beta re-attempt resolves it or the owner accepts the section
   as-is in writing; the acceptance is recorded on the record.
2. **Delivery demonstration.** Two classes, never conflated in any
   receipt or display:
   - **Dry-run (nonbillable):** plan → order → review executed against
     the project with every effect stubbed at the gate; proves the
     workflow fits this repo's gating (D8).
   - **Authorized:** a real low/medium-risk PR, reviewed and — only
     where the project already carries recorded merge consent —
     merged through the existing gates. Without that consent the class
     is unavailable and Alpha says so; it is never simulated.

Alpha closes through the existing handoff with an `AlphaDisposition`:
`proved`, `owner_held`, `partial`, or `blocked`, each with its reason.

## Exit into Sprint 1

On Alpha closing `proved`, or `owner_held` / `partial` with the owner's
recorded acceptance of the package, the close triggers Sprint 1
planning (`weekly_planning` for sprint 1) for that project. The trigger
fires even when an unrelated owner hold exists: a hold gates the item
it names (per the gate's action scoping) and never the planning
trigger. Planning is not execution — the hold still gates its own item
when planning reaches it.

## Pause and resume

A Sprint 0 operation is claimed and leased like any startup operation.
Pausing leaves the operation where it stands; resuming reopens the
**same** operation as a new attempt under the existing reopen triggers
(`operator_retry`, `owner_retry`, `reconcile`, …). Resume implies no
change to caps, grants, consent, cadence or enrollment, and asks for
none.

## Migration

- Legacy projects: untouched. No record is created for them by this
  change.
- A project mid-Beta or mid-Alpha when this ships: its record's phase
  value is its Sprint 0 stage; nothing else is inferred.
- Existing sprints, decisions and baselines: never rewritten. A project
  that already runs normal sprints does not get a retroactive Sprint 0;
  giving it one is a separate owner approval per project [OWNER].

## Acceptance

On the test tenant, with enrollment on for two fixture projects only:

1. A greenfield fixture and a mature fixture each complete Sprint 0 and
   produce a package whose every section is `verified` or `unknown`
   with a reason — no section absent, none silently filled.
2. Planted-error test: one Beta fact is deliberately wrong (a required
   check that does not exist). Alpha's re-verification must contest
   that section; an Alpha that copies Beta fails the run.
3. The greenfield fixture's Alpha dry-run passes; the mature fixture's
   authorized demonstration merges only under its recorded consent.
4. Sprint 1 planning exists for both projects after close, and an
   unrelated owner hold placed before Alpha closes does not stop the
   trigger.
5. A legacy project on the same tenant plans and runs throughout,
   untouched.
