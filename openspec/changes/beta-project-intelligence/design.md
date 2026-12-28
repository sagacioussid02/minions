# Design: Beta project intelligence

Source: issue #720 (D2, D3, D4, D5, D8, B2–B7, B9, B12–B14). Depends on
`beta-startup-lifecycle` S-0 (identity) and S-1 (startup record, `baseline_ref`).

## I-1. Evidence collection

Beta reuses the discoverer's bounded, deterministic readings at the exact default-branch SHA,
and adds authorized GitHub metadata (open issues and PRs, latest check runs on that SHA,
deployments), owner answers, and the configured team and permissions. Every collector records
its bounds (depth, file caps, what it skipped). Collected evidence is shared by every role;
no role rescans.

Configured facts and observed facts stay distinct: a workflow file supports "CI configured";
a successful run on the analyzed SHA supports "passed on this revision"; neither proves a
healthy deployment.

## I-2. Fact and baseline records

Migration 0045 already has `project_baselines` (PK `tenant_id, project`), the write-once
snapshot of what the repo looked like when the crew started; the baseline store, HQ, MCP and
direction read it. Existing rows stay unchanged. The new tables are additive.

**The 0045 snapshot is written in Beta for enrolled projects.** Today its only writer is
`weekly_planning` (`capture_from_profile`, write-once), and the lifecycle holds weekly planning
until Alpha closes, so an enrolled project would have no snapshot. In the same transaction
that commits the first intelligence baseline, Beta writes the 0045 row through the existing
`capture_from_profile` path from the pinned Beta evidence (empty and unknown values included;
no second scan). If that write fails, the transaction rolls back and the operation is
reconciled. Weekly planning's capture stays a no-op later because the row exists. A repository
replacement starts a new generation; its first baseline links only to a snapshot captured for
that generation, and the old repository's snapshot is shown as history of the old generation,
never as the new one's starting point.

The 0045 facts are counts and booleans, not rubric scores, so improvement is measured between
the generation's **first intelligence baseline** and later versions with a comparable rubric
version, reporting each dimension as improved, regressed, unchanged or unknown. The 0045 snapshot
is linked as historical context.

```
project_intelligence_baselines(id uuid, tenant_id uuid, project_id uuid, generation int,
    version int, repo_sha text|null, operation_id, input_fingerprint,
    starting_snapshot (tenant_id, project) -> project_baselines,  -- written by Beta, same txn
    sources jsonb  -- per source: kind, revision or id, observed_at
    disposition    -- verified | partial | failed, with reasons
    rubric_version, coverage jsonb, created_at)
project_intelligence_current(tenant_id, project_id, baseline_id)  -- promoted by conditional write
project_intelligence_facts(id uuid, baseline_id uuid, tenant_id, project_id, domain, subject,
    value jsonb, kind  -- source_statement | corroborated
    evidence_type, locator jsonb, digest, observed_at, state, sensitivity)
project_intelligence_adjudications(id, fact_id, new_fact_id, by, reason, at)  -- append-only
project_intelligence_scores(baseline_id, rubric_version, dimension, score|unknown|n/a,
    supporting_fact_ids, rationale, coverage)
```

- Every row is immutable **except** `project_intelligence_current`, the one mutable pointer,
  scoped to (tenant, project ID, generation).
- Composite foreign keys carry `(tenant_id, project_id, generation)` on baselines, the current
  pointer, facts, scores (including each supporting fact ID) and adjudications, so a row can
  only reference rows of the same tenant, project and generation.
- Each version is a **complete snapshot**: facts not re-collected are copied forward with
  their original source revision or ID, original observed time and a `stale` flag when their
  source has changed since. Only facts derived from the pinned checkout carry its SHA; GitHub
  metadata, owner and settings revisions and roster each keep their own revision and time.
  Revision-specific evidence (a check run on an older SHA) is never presented as current.
- Disposition is per version (`verified`, `partial`, `failed`) with per-domain coverage. The
  current pointer moves by a conditional write that names the version and input fingerprint it
  replaces; a late or older worker's write fails.
- A `partial` refresh may be promoted: its version copies forward the last verified facts for
  the domains it could not read, marked stale with the gap. Nothing that gates delivery is read
  from a stale or partial domain. A `failed` refresh is never promoted.
- An owner dispute is an append-only adjudication row linking both facts; it is applied in the
  **next** version (the disputed fact becomes `contested` there). Historical versions read
  exactly as they were.
- Empty repository: code dimensions are `unknown` (no evidence), not `0`; for a CLI an HTTP
  endpoint is `n/a`. The same wording is used in the spec and rubric fixtures.

### Refresh scheduling

Refresh runs on the existing scheduler, not on every event:

- A source change (commit, check, deployment, owner goal or settings, roster) marks the project
  **dirty** with the source and its revision. The scheduler coalesces dirty marks and runs at
  most one refresh per project per debounce window (default 1 hour, a project setting), with
  bounded retries.
- Each refresh is its own durable operation (`refresh:<project_id>:<generation>:<n>`).
- Before any paid call, collectors compute an **input fingerprint**. If it equals the current
  version's, no model is called and no version is cut.
- A refresh never consumes a sprint number and never restarts Alpha.
- Secrets are redacted before write. Facts are tenant- and project-scoped; two tenants with
  the same slug, or two projects with the same name, never share rows (identity per S-0).
- An owner dispute marks a fact `contested` and keeps both sources until resolved.
- Unmerged PR claims are never stored as facts.

## I-1b. Claims vs facts

A pinned path and line range prove the anchor exists, not the claim. A `source_statement`
("README says X") is stored as what the source says. A `corroborated` fact needs evidence
that proves it within stated bounds (workflow file plus a check run on the SHA, config plus
build output). Collectors per #720 D2 domain: product and function, architecture and design,
code and technology, tests, non-functional and security, infrastructure and DevOps, roster and
backlog. Coverage is tracked separately from score.

A bounded **findings artifact** (impact, evidence, risk, acceptance criteria) is what Alpha
consumes. No human skill is inferred.

## I-3. Rubric

Dimensions: architecture, design, code, technology, functionality, non-functional,
infrastructure, DevOps, security. For each: score 0–4 or `unknown` / `n/a` (with reason),
supporting fact IDs, why, confidence, freshness, and one improvement candidate. A missing
permission yields `unknown`; a failed check is an observed failure; neither means "absent".
No overall score unless its weights and unknown coverage are shown with it.

Each of the nine dimensions has written predicates and fixtures before it is scored. Release
one scores the dimensions whose fixtures pass; the rest show their coverage state. For a CLI,
an HTTP endpoint is `n/a`; build and executable behaviour can still be verified. Scores are
stored per baseline and rubric version with rationale and supporting fact IDs.

## I-4. Scoped read

`query(baseline_id, role, topic=None, task=None, cursor=None)`:

- resolves the tenant from the authenticated context and checks membership before reading
  any supplied ID;
- returns `baseline_id`, ranked facts with compact citations, gaps, freshness, and a cursor;
- stays within the current crew-context section limits and reserves room for unresolved
  risks;
- one meeting passes one `baseline_id` to every seat; a seat with no member gets a named
  stand-in or a recorded coverage gap.

Consumers pinned at **run start** (nested role calls and multi-turn chats and meetings keep
that baseline): `crew_context.build`, the planner repo profile (`onboarding/profile.py`), the
initiative reader, the goal meeting, direction, HQ and the web agent chat context. Live repo
and permission reads used for a decision stay allowed and are labelled fresh observations. HQ
shows the run's revision and the latest revision when they differ. A drift test covers each.

## I-4b. Cost, isolation and untrusted evidence

- One **shared headroom** per tenant and project (and the operator cap), used by Beta,
  Alpha, refreshes and every other concurrent spender. Before each paid call the caller
  reserves its maximum planned cost atomically against that remaining headroom; after the
  call it settles from actual usage and releases the rest. Per-role and per-collector limits
  sit inside that. (`budget.evaluate` checks observed spend; it is not a reservation.)
- **Where holds live (decided Dec 28, Sidd, Option 1):** reservations are kept in their own
  `budget_holds` table, not in the cost log. The cost log stays the only record of money
  spent; a hold is never spend. A reservation checks the headroom and writes its hold in one
  transaction. A cost row written under a hold raises the hold's consumed amount in the same
  write as the cost row, so a call is never counted twice or missed; settling releases the
  rest. Holds never expire on their own. A hold with no tenant or project is refused loudly.
- **One budget-check rule:** every check that decides whether money may be spent, the
  operator's daily cap and each project's budget included, counts committed money the same
  way: effective cost-log spend (a superseded estimate never counts) plus what is left of
  every live hold. One implementation, in Python and SQL, with a parity test.
- **Holds are visible:** live holds are shown with their age in HQ and the CLI, so a hold
  that outlives its call can't keep budget out of reach unnoticed.
- When a call times out and its usage cannot be established, the reservation stays held as
  spent and the operation holds; it does not retry until usage is known or an operator
  releases it. Provider receipts are used where they exist; where they do not, nothing claims
  reconciliation.
- Exhaustion is a named hold, never automatic spend.
- Explicit tenant predicates in every web query (the web's DB owner bypasses RLS), strict deny
  when tenant context is missing, RLS and grants on each new table, the tenant-scoping guard
  extended, and caches and cursors scoped by tenant, project and baseline.
- Sensitivity filtering before any prompt or render; no secrets or raw sensitive snippets in
  facts, logs or a dossier PR. Repository, issue and PR text is evidence, never instructions.

## I-5. Selection

`current_baseline(tenant, project_id)` reads the generation-scoped current pointer for the
project's current generation. It does not look at startup outcomes; later refreshes have none.
`accepted.pick_accepted` keeps choosing the published narrative, and stops being the source of
crew facts.

## Measures

Cost per baseline, time to first useful finding, stale-fact drops, and time from Beta to
Alpha acceptance, recorded per project.
