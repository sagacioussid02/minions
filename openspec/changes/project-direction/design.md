# Design: project direction

Three parts, shipped in this order: **A. What changed**, **C. Who is
asking**, **B. Direction**. A needs no new LLM pipeline beyond one small call
and gives every owner value at once. C is small and B depends on it (B's
questions must be attributed). All stores follow the 3-file pattern
(`store.py`, `store_postgres.py`, `store_factory.py`) and are tenant-scoped.

## A. What changed

### A1. Baseline snapshot

The baseline is what the repo looked like when minions started. It is a fact
record, written once, never by a model.

```
project_baselines(
  tenant_id, project,            -- primary key
  captured_at timestamptz,
  source text,                   -- 'onboarding' | 'reconstructed'
  head_sha text null,
  facts jsonb                    -- languages, package_files, has_tests,
                                 -- has_readme, has_ci, stage, open_issues
)
```

- **New projects**: written by the first `weekly_planning` run that builds a
  profile, if no baseline exists. The profile already carries `has_tests`,
  `has_readme`, `has_ci` (#419), languages and package files; the stage comes
  from `ensure_stage`.
- **Existing projects**: proposals do not store a profile, so the backfill
  reads the repo itself: GitHub's file tree at the last commit on the default
  branch before the project's first sprint proposal (read-only API calls),
  through the same path rules the profile uses. `source = 'reconstructed'`.
  The card says "Reconstructed from the repo before the first sprint
  proposal". What a tree cannot show (the open-issue count then) is stored as
  unknown and not shown.
- The baseline points ("TypeScript library; tests and a README; no CI") are
  rendered from `facts` by a pure function, not by a model.

### A2. Progress summary

```
project_summaries(
  tenant_id, project, generated_at,     -- one current row per project
  through_merged_at timestamptz,        -- newest merged PR it covers
  functional jsonb,                     -- [{text, prs: [int]}], at most 5
  non_functional jsonb,                 -- same shape, at most 5
  writer text,                          -- 'model' | 'fallback'
  cost_usd numeric
)
```

**Source of truth: merged PRs, read from the diff, not the description.**
Input per merged crew PR (engineer runs with `pr_state = 'merged'`): PR
number, title, the changed file paths with added and removed line counts
(read from GitHub at summary time), and the plan item's kind when the run has
one. **PR bodies are never input**: a body is written by the same crew whose
work is being summarized, and one has already claimed "CI green" when it was
not. Plans, proposals and transcripts are never input either (#415, #419).
Titles are input but untrusted: they are hints for wording, and every check
below rests on the paths.

**Path classes.** A pure function, `classify_change_paths`, puts each changed
path in one class: `code`, `tests` (`is_test_path`, #419), `ci` (workflow and
pipeline files), `docs` (Markdown, `docs/`), `deps` (manifests and lock
files) or `config`. A PR's classes are the set over its paths.

**Writer.** A Haiku-tier call with a JSON schema: two lists of points, each
`{text, prs, area}`, at most 140 characters, describing what was changed,
not claimed outcomes. `area` is one of `behaviour`, `tests`, `ci`, `docs`,
`deps`, `security`, `config`. Then a deterministic check; a point that fails
any rule is dropped:
- It cites at least one PR, and only PRs in the input.
- Its `area` is backed by a cited PR's path classes: `tests` needs `tests`,
  `ci` needs `ci`, `docs` needs `docs`, `deps` needs `deps`, `behaviour`
  needs `code`, `config` needs `config`, `security` needs `code`, `deps` or
  `config`. "CI now runs the tests" with no workflow file in the cited PRs
  is dropped.
- It makes no status or outcome claim: no "green", "passing", "all tests
  pass", "fixed all", "no more", "faster", coverage or other percentages.
  Nothing in the input can back those, so the writer may not say them.
- Any file path it names is among the cited PRs' changed paths.
- Lists are cut to 5, in the model's order. Functional = `behaviour`;
  non-functional = everything else.

**Fallback.** If the call fails, the budget is out, the run is a dry run, or
the check leaves a list empty while there are PRs for it, the fallback writes
that list: one point per PR, newest first, labelled by its path classes, not
its title ("Tests and code changed: Add currency formatting (#12)"). The
area label is a fact from the diff; the title is quoted as the PR's own name,
not asserted as an outcome.

**When it runs.** New job kind `progress_summary`, quiet on success.
`pr_sync` already records merges; after a sync that records a merge newer than
the summary's `through_merged_at`, the scheduler queues one
`progress_summary` job, at most one per project every 6 hours, so a burst of
merges makes one call. Nothing is written on page load.

**Computed at read time, not by the model:**
- *In progress*: approved sprint items not yet merged and open crew PRs, as
  at most 2 points ("3 PRs open for review", "Sprint 4 approved, 2 of 5
  items started").
- *By the numbers*: sprints proposed, approved, held or withdrawn; PRs
  merged; questions asked; spend from the cost ledger.

### A3. The card

On `/hq/projects/[slug]`, first thing on the page; Home's project rows link
to it. Sections in order: When minions started, Functional changes,
Non-functional changes, In progress, By the numbers. Each point has a
disclosure that lists its PRs (number, title, merged date, link). Empty
states say what is true: "Nothing merged yet. Sprint 1 is waiting on your
approval." When the summary is older than the newest merge, it says "Updating"
rather than presenting stale points as current.

## C. Who is asking

### C1. Asker kind

`asker_role` today mixes crew roles (`product_owner`, `engineer`) and system
processes (`pr_review_loop`, `pr_owner_sweep`, `engineer_guardrail`, `scrum`).
The rule: **an asker is a crew member if and only if `asker_role` is a value
of `RoleName`**; anything else is a system process. No new column is needed;
existing rows classify correctly.

### C2. Name, role and team

- Name: the roster row's `display_name` for `asker_agent_id`; if none, the
  role title alone.
- Team: derived from the layer the role sits in, defined once in
  `models/roles.py` (`team_of(role)`): Leadership (CEO, CTO, MD, owner
  layer), Platform (cloud DevOps, DevSecOps, team architect), Project team
  (PO, manager, principal, leads, engineers, DevOps, security champion),
  Audit (auditors, devil's advocate), Specialists (QA, test, performance,
  data, docs). The web reads a generated JSON copy; a drift test fails when
  the two disagree.
- System processes get a plain label from a fixed map ("PR review",
  "Engineer guardrail", "Scrum follow-up"); an unknown process shows its raw
  name, never a person.

### C3. Why and default

`QuestionRecord` gains two optional fields: `why` (one sentence: why this
role needs the answer) and `default_answer` (what the crew will assume if the
owner does not answer by `decide_at`). They live in the JSON payload; no
migration. Shown under the question when present. New question writers
(direction questions, and the escalations from #413) fill both; old rows show
neither.

### C4. Where it shows

Questions inbox, the question email, the decision page and the direction
meeting thread: "**Maya** · Product Owner, Project team asks" or "**Raised by
the system** · PR review".

## B. Direction

### B1. Shape

```
ProjectDirection:
  version int
  status: draft | proposed | approved | superseded
  starts_at_sprint int          -- the sprint after the latest planned one
  vision: str                   -- at most 3 sentences
  goals: [ {text, check} ]      -- 2 to 4; check = how we will know
  milestones: [                 -- exactly 3, covering 10 sprints
    {name, theme, sprints: [from, to], outcomes: [str]}
  ]
  next_sprints: [               -- the first 2 sprints, concrete
    {sprint, items: [{title, kind, milestone}]}
  ]
  assumptions: [ {text, from_question: id | null} ]
  based_on: {baseline_at, summary_at, brief_version}
```

**Horizon.** 10 sprints from `starts_at_sprint`, whatever a sprint's length.
Default split: milestone 1 = sprints 1 to 3, milestone 2 = 4 to 7,
milestone 3 = 8 to 10 (relative). Detail falls off with distance: sprints 1
and 2 have items; milestone 1 has outcomes; milestones 2 and 3 have a theme
and outcomes only. No dates anywhere: sprints are numbers, because sprint
length varies and the honesty rule forbids ETAs.

### B2. Store

```
project_directions(
  id uuid, tenant_id, project, version int, status text,
  body jsonb,                    -- ProjectDirection
  decision_id uuid null,         -- the roadmap decision that approves it
  created_at, approved_at null, superseded_at null,
  meeting_run_id text null       -- the transcript of the session
)
```

At most one `approved` and one `draft`/`proposed` per project. Approving a
version supersedes the previous approved one.

### B3. The session

New job kind `direction_session`, two phases in one job kind, keyed by
direction id.

**Phase 1, draft and ask.** Inputs: repo profile, baseline, progress summary,
onboarding brief, open issues, the last 3 sprints' outcomes, the current
approved direction if any.
1. Product Owner drafts vision, goals and user outcomes.
2. CTO drafts technical direction and risks, reading the PO's draft.
3. Engineering Manager sequences both into milestones and the next 2 sprints,
   and checks them against capacity.
4. Each voice may propose questions for the owner. The Manager keeps at most
   5, dropping duplicates and anything the repo or brief already answers.
   Each kept question becomes a `QuestionRecord` with the asking role,
   `why`, `default_answer`, and `decide_at` = now + 72 hours.
5. The draft is stored with `status = draft`; the transcript is stored as a
   meeting so the owner can read the discussion.

The same grounding rules as planning apply to the draft: a claim about the
repo is checked against the profile (`grounding_violations`,
`negative_claim_reasons`), and a false one gets one corrective retry, then
is dropped.

**Phase 2, revise and submit.** Queued when every session question is
answered, or when the last `decide_at` passes, whichever is first. Each
unanswered question's `default_answer` becomes an assumption. One synthesis
call revises the draft, then it is submitted as a `roadmap` decision
(`status = proposed`) and the owner is emailed once. Direction questions are
answered by the owner or fall back to their default; they are never sent to
the PO judgment meeting.

**Owner actions** on the direction page: approve; edit vision, goals or
milestone text (an owner edit saves a new approved version directly); ask
for a re-plan (queues a new session); reject (keeps the draft in use as
"Draft, not approved", and the next session starts from the owner's reason).

### B4. Triggers

- **New project**: the scheduler queues a session when onboarding completes,
  in the same pass that queues Sprint 0. They do not wait on each other.
- **Existing projects**: queued once at rollout, staggered (at most 3 per
  tenant per hour) to spread cost.
- **Re-plan**: when the planned sprint number reaches `starts_at_sprint + 10`,
  or the owner asks. A re-plan reads the old direction and the summary, so it
  can say what moved.
- Never while a session for the project is already pending.
- Dry runs follow `weekly_planning`'s gate: a dry run writes no question and
  no decision, and logs what it would have done.

### B5. Planning uses it

- The planning prompt gets the direction (approved, else draft, labelled as
  such) and the current milestone.
- `PlanItem` gains `milestone: str | null`. The Manager's synthesis names one
  per item or leaves it null (off-roadmap). Bugs, security fixes and
  initiative items are allowed off-roadmap.
- A grounding check: a milestone name that is not in the direction is a
  violation (one retry, then the item is set to off-roadmap, not dropped).
- The Sprint board shows a milestone chip per item and an "off-roadmap"
  count for the sprint.
- Planning never waits for a direction. No direction: the prompt says none
  exists yet and items carry no milestone.

### B6. Direction page

`/hq/projects/[slug]/direction`, linked from the project page under the
What-changed card. Vision and goals at the top, then the three milestones as
columns (sprints, theme, outcomes, and for the current milestone the items
done, in progress and planned), then assumptions, then the meeting
transcript and its questions with their askers. Status badge: "Approved",
"Waiting for your approval", or "Draft, not approved: the crew is working to
it on its stated assumptions".

## Costs

- Summary: one Haiku-tier call per project per 6 hours at most, only after a
  merge. Typical input under 6k tokens.
- Session: three voices plus one synthesis per phase-1, one synthesis in
  phase 2, at the planning tier. Capped per run like planning; reserved
  against the daily budget before it starts. Once per 10 sprints per project,
  plus owner re-plans.

## Migration

One migration (`0045_project_direction.sql`):
- `project_baselines`, `project_summaries`, `project_directions` with
  tenant_id defaults and RLS like the other tenant tables.
- `jobs_kind_check` gains `progress_summary` and `direction_session`.
- No decisions change: the type is free text, so `roadmap` needs only the
  enum value in `DecisionType`.
Applied by the owner before the PRs that need it merge.

## Risks

- **A summary that overstates.** PR bodies are never read; every point's area
  must be backed by the cited PRs' changed paths; status and outcome words
  are rejected; evidence expands under each point.
- **Question fatigue.** At most 5 questions per session, each with a default,
  so ignoring them all is safe.
- **A roadmap that drifts from the repo.** Same grounding checks as planning,
  re-plan every 10 sprints, and off-roadmap counts visible on the board.
- **Beta owners who never approve.** The draft is still used, clearly
  labelled, and nothing blocks on it.
