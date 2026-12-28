# Design: Company Knowledge + Sprint Contract

Read with `beta-project-intelligence` (#724 draft), whose records, collectors,
versioning, rubric and query merged in #733–#741. This change turns them on for
every project and adds the retro, the sprint contract and outcome contracts.

## K-1. Identity: every project, not only enrolled ones

Intelligence records key on `(tenant_id, project_id, generation)`.
`tenant_projects` already carries `project_id` (uuid) and `current_generation`
for every tenant project, legacy included, so a legacy project gets a baseline
through `startup.identity.ProjectRef` with no new column.

- `startup_mode` and enrollment are untouched. A legacy project's baseline is a
  read model; it does not start Beta, Alpha or a Sprint 0.
- A legacy project's first baseline is written with `insert_version` and
  `promote(expected_baseline_id=None)`, **without** `commit_first_baseline`.
  That function also writes the 0045 starting snapshot, which weekly planning
  already writes for legacy projects; writing it twice would make two
  snapshots disagree.
- Local JSON mode with no tenant uuid records `refresh skipped: no project
  identity` and plans exactly as today.

## K-2. Refresh: deterministic, idempotent, on the existing queue

One function, `intelligence.refresh.refresh(ref, *, reason)`, used by every
trigger:

1. Resolve the default-branch head SHA of the project's checkout (the clone
   `working_tree` already keeps).
2. Read GitHub inputs (check runs on that SHA, deployments, open issues and
   PRs) with the existing GitHub client; a read that fails is `None`, which
   the collectors record as a gap, never as "absent".
3. Read owner inputs (approved direction and roster) from their stores.
4. `collect_all` → `source_revisions` → `next_version` (fingerprint skip:
   unchanged inputs write nothing) → `score_version` → `insert_version` →
   `promote(expected_baseline_id=<current at step 1>)`.
5. A lost promotion race is a recorded no-op, not an error. The newer version
   stays current.

Triggers, all on jobs that already exist, so the `jobs.kind` CHECK
constraint (which lists every kind) is not altered:

- **after new merges**: the `progress_summary` job, which the scheduler
  already queues for a project when a merge is newer than its summary (at most
  every 6 hours), refreshes the baseline from the merged head after writing its
  summary. A refresh failure is one line in that job's summary, never the job's
  failure;
- **before planning**, inline, when the current baseline's `repo_sha` is not
  the head planning is about to read (K-3). Bounded by a timeout; on failure
  planning continues with the previous pin, or with none, and says so. Planning
  runs on every project's cadence, so this is also the daily backstop for
  changes that arrive without a merge (issues, checks, direction).

A dedicated `intelligence_refresh` job kind would need an `ALTER` of the
existing `jobs_kind_check` constraint. That is a change to an existing table,
so it is not in this change; it can be proposed later with the owner if the
two triggers above prove too coarse.

Cost: no model calls. Bounds are the collectors' own (`MAX_FILES`,
`MAX_READ_BYTES`, Git timeouts). Writes go only to the additive
`project_intelligence_*` tables from #733.

Kill switch: `MINIONS_INTELLIGENCE_REFRESH=off` stops every trigger and leaves
planning as it was. Unset means on, because refresh spends nothing, writes only
its own tables and changes no decision. **This default needs the owner's
confirmation before the first production run**, since it is new production
data.

## K-3. Planning reads one pinned baseline

Weekly planning, at run start and after the inline refresh:

- `pin()` the current baseline; the decision payload records
  `knowledge: {baseline_id, version, repo_sha}`. At close the payload also
  records `drift()`, so HQ can show "planned from v3, v5 is now current".
- The PO and manager prompts get a "What we know about <project>" section built
  from `query(role=…)`: up to 20 role-ranked items with risks first, each with
  its fact id and citation, plus gaps and withheld counts. Restricted facts are
  never rendered (query already withholds them).
- A plan item gains an optional, additive `evidence_facts: list[str]`.
- Citations are validated with `query(fact_ids=…)` against the **pinned**
  baseline. A foreign or stale id (another project, tenant or version) is
  recorded on the decision as `rejected citation <id>` and dropped from the
  item. It never borrows a fact from another baseline.
- **Shadow first.** In this change an uncited item is still planned. The
  decision records citation coverage (cited items, rejected ids). Making
  citations a planning gate changes how sprints are planned and approved, so it
  waits for the owner's yes and its own PR.

The existing inputs (repo profile, project summary, dossier, learning note)
stay. Removing any of them is out of scope.

## K-4. Retro: lessons from receipts

At terminal sprint close (the existing `learning/sprint_close.py` path):

- Gather the sprint's receipts: engineer runs and their end states and reasons,
  merge receipts (PR number and merge SHA from GitHub), reverts, preflight
  failures by step, the floor verdict, and the owner's thumbs and look-into on
  the sprint review question.
- Group them by role and cause with **deterministic rules** (for example
  "two orders ended blocked at preflight step `npm test`", "the owner marked
  'look into' on the README order"). Each group becomes a lesson candidate with
  its source ids. A model may later word a lesson, but it never adds a source
  or a claim; model prose is never stored as a fact.
- Keep at most five lessons per role per sprint, ranked by impact (owner
  feedback, then reverts and blocks, then repeats).
- Write them to `agent_learning` with the sources, and mark the event rows they
  summarize as superseded by the lesson. Raw rows stay; history is kept.
- Write a retro ritual record that lists what merged (by merge receipt), what
  was blocked and why, the owner's feedback, and the lessons. Every line points
  at a receipt.

Open design check before building: whether `agile_rituals` or `agent_learning`
has a database CHECK constraint on ritual kind or source type. If adding `retro`
needs an `ALTER` on an existing table, that PR goes to the owner first.

## K-5. Lessons are used, or they decay

- `learning_note_for` stamps `last_used_at` on every lesson it returns
  (the store's `mark_used` exists and is never called today).
- A plan item may cite a lesson in an additive `evidence_lessons` field. A
  lesson cited by a later item counts as applied.
- A lesson not read by any plan for three closed sprints is superseded with the
  reason `decayed`. One cited and applied stays.
- HQ and the retro show lessons written, read and applied per sprint.

## K-6. Sprint contract (shadow)

The plan answers each category: feature, fix, devops, infra/cost, docs,
security. For each one there is at least one item, or an N/A with a reason that
cites a fact id or the owner's direction.

- An N/A with no cited reason, a rename-only or duplicate item, or a category
  answered by filler is reported on the decision as a contract gap.
- **Feature flags:** a user-facing feature declares a rollout contract (K-7)
  where the baseline shows an existing flag mechanism. The devops collector
  gains a deterministic `flag_mechanism` fact (known libraries and config
  files). With none, the plan records "no flag mechanism" for the owner (open
  question 2).
- **Cost:** an infra/cost item cites measured evidence only: CI run durations
  from check runs, workflows without dependency caching, build artifact size
  where a build receipt exists, declared dependencies never imported (marked
  inferred). It states no savings figure unless K-7 measures one (open
  question 1).
- **Merged is not released.** A merged item behind a flag shows as "merged,
  off" until a deploy or flag receipt shows it on.
- **Shadow only.** The contract gaps are shown on the decision and in the
  sprint review. They do not block approval or change the floor. The decision
  also records the capacity-based target the floor would have used, so a later,
  owner-approved change can be argued from data. The small-repo cap and floor
  stay as they are.

## K-7. Typed outcome contracts

Additive `WorkCheckKind` values, used only when an item declares them; the
existing four kinds are unchanged.

- `behavior`: a named test that the #747 head-test evidence shows failing on
  the base and passing on the head. Only for behavioral changes; a docs or infra
  item never needs one, and a test written to fail on purpose earns nothing.
- `rollout`: a flag key exists, defaults off, and tests pass in both states.
  Result: "merged, off" until a release receipt.
- `finops`: a metric from an allow-list (`ci_duration_s`, `artifact_bytes`)
  with a base receipt and a head receipt from deterministic sources. Without
  both receipts the result is `unknown`, never pass.

No model-generated command is ever run as a check.

## Failure behavior

Every new gate fails visibly and narrowly. An unreadable source is a gap. A
refresh failure plans with the previous pin. A rejected citation drops that
citation only. A contract gap is a report, not a block. Hard stops stay where
they are today: spend, tenant isolation and destructive actions.

## Measures

On go-tally and ts-tally for two sprints after K-3 ships:

- items with at least one valid citation, and rejected citations;
- planned-from version and drift at close;
- lessons written, read and applied;
- contract gaps per category;
- owner thumbs on the sprint review.

These are observations in shadow, not targets.
