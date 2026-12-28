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
direction read it. It stays as is, as the anchor improvement is measured against. The new
tables are additive:

```
project_intelligence_baselines(id uuid, tenant_id uuid, project_id uuid, generation int,
    version int, repo_sha text|null, starting_snapshot (tenant_id, project) -> project_baselines,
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

- Every row is immutable and carries `(tenant_id, project_id)` with composite foreign keys.
  Facts are copied into a new baseline rather than shared across baselines.
- A new version is cut whenever any source changes (a Git SHA, an owner goal, a check, a
  deployment, the roster), each with its own observed time. Same-SHA refreshes are versions too.
- `current` moves only by a conditional write from the version it replaces. A late, older
  worker cannot move it back.
- A `partial` version may become current only per domain: verified domains from the last
  verified version are kept with freshness and gap marks, and nothing that gates delivery is
  read from incomplete evidence.
- An owner dispute is an adjudication row linking both facts; nothing is mutated.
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

- One budget **reservation** per startup operation, recorded against the existing ledger with
  per-role and per-collector limits; retries draw from it; an ambiguous provider call is
  reconciled before another is made; exhaustion is a named hold, never automatic spend.
  (`budget.evaluate` checks observed spend; it is not a reservation.)
- Explicit tenant predicates in every web query (the web's DB owner bypasses RLS), strict deny
  when tenant context is missing, RLS and grants on each new table, the tenant-scoping guard
  extended, and caches and cursors scoped by tenant, project and baseline.
- Sensitivity filtering before any prompt or render; no secrets or raw sensitive snippets in
  facts, logs or a dossier PR. Repository, issue and PR text is evidence, never instructions.

## I-5. Selection

`current_baseline(tenant, project)` is the newest baseline whose startup outcome was
`verified` (or `partial`, flagged). `accepted.pick_accepted` keeps choosing the published
narrative, and stops being the source of crew facts.

## Measures

Cost per baseline, time to first useful finding, stale-fact drops, and time from Beta to
Alpha acceptance, recorded per project.
