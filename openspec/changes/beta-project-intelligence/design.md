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

```
project_baselines(id uuid, tenant_id uuid, project_id uuid, generation int, repo_sha text|null,
                  created_at, rubric_version, coverage jsonb, supersedes uuid|null)
project_facts(id uuid, baseline_id uuid, domain, subject, value jsonb, evidence_type,
              locator jsonb, digest, observed_at, state, sensitivity)
```

- Rows are immutable. A refresh writes a new baseline that may reuse unchanged facts by
  reference, and marks dependent recommendations stale when their inputs changed.
- Secrets are redacted before write. Facts are tenant- and project-scoped; two tenants with
  the same slug, or two projects with the same name, never share rows (identity per S-0).
- An owner dispute marks a fact `contested` and keeps both sources until resolved.
- Unmerged PR claims are never stored as facts.

## I-3. Rubric

Dimensions: architecture, design, code, technology, functionality, non-functional,
infrastructure, DevOps, security. For each: score 0–4 or `unknown` / `n/a` (with reason),
supporting fact IDs, why, confidence, freshness, and one improvement candidate. A missing
permission yields `unknown`; a failed check is an observed failure; neither means "absent".
No overall score unless its weights and unknown coverage are shown with it.

The first release scores only what its fixtures prove: identity, repository profile, build
and test evidence, owner goals, roster, and a few fully evidenced findings. Every other
dimension is shown with its coverage state.

## I-4. Scoped read

`query(baseline_id, role, topic=None, task=None, cursor=None)`:

- resolves the tenant from the authenticated context and checks membership before reading
  any supplied ID;
- returns `baseline_id`, ranked facts with compact citations, gaps, freshness, and a cursor;
- stays within the current crew-context section limits and reserves room for unresolved
  risks;
- one meeting passes one `baseline_id` to every seat; a seat with no member gets a named
  stand-in or a recorded coverage gap.

`crew_context.build` reads the current baseline through `query`; HQ renders the same
revision, with a drift test like crew-context's.

## I-5. Selection

`current_baseline(tenant, project)` is the newest baseline whose startup outcome was
`verified` (or `partial`, flagged). `accepted.pick_accepted` keeps choosing the published
narrative, and stops being the source of crew facts.

## Measures

Cost per baseline, time to first useful finding, stale-fact drops, and time from Beta to
Alpha acceptance, recorded per project.
