# Beta project intelligence

Owner request (Dec 28, 2026), from issue #720. The second of two changes. It depends on
`beta-startup-lifecycle` (identity, the startup record and the action-aware authorization) and adds what Beta
**produces**: versioned evidence, an evidence-backed maturity score per dimension, and one
scoped read every role uses.

## Why

Checked against `main` at `8104812`:

| Need | What exists | Gap |
|---|---|---|
| Evidence pinned to a revision | `crews/discoverer` readings (tree, manifests, CI files, README, commits, hotspots) and a dossier draft | No fact records; no issue/PR/check/deployment inventory; coverage limits not recorded |
| Fresh intelligence wins | `dossiers/accepted.pick_accepted` prefers a settled (merged/kept) dossier over any newer verified draft | An old published dossier eclipses a newer verified analysis |
| Publication vs truth | Owner may decline the dossier PR | Declining publication is not separated from rejecting the facts |
| Maturity | Nothing | No rubric; "unknown" and "absent" are not told apart |
| Every role reads the same facts | `crew_context.build` ships a bounded summary of the accepted dossier | No per-role, per-task retrieval of supporting evidence; HQ and the crew can read different revisions |

## What changes

1. **Fact records** (`project_intelligence_facts`), immutable, per baseline: domain, subject, value,
   evidence type, source locator and digest, observed time, verification state
   (`observed`, `inferred`, `recommendation`, `contested`, `unknown`) and sensitivity.
2. **An intelligence baseline** (`project_intelligence_baselines`, not `project_baselines`:
   that table, from migration 0045, is the write-once starting snapshot that direction, HQ
   and MCP read, and it stays as the historical anchor). Each collection gets its own version
   with per-source observed times, a validation disposition and a link to the starting
   snapshot; a current pointer is promoted by a conditional write.
3. **A versioned maturity rubric**: 0 absent (confirmed), 1 initial, 2 configured but
   unproven, 3 verified on observed evidence, 4 mature with monitoring and recent checks.
   `unknown` and `n/a` are separate from 0. A deterministic rule assigns each score from fact
   IDs; a model may explain it, never set it.
4. **One scoped read**, `intelligence.query(baseline_id, role, topic, cursor)`, tenant from
   the authenticated context, returning ranked facts with compact citations, gaps and
   freshness, within today's crew-context section limits. Every current reader of dossier
   facts moves to it for enrolled projects, pinned at run start: crew context, the planner's
   repo profile, the initiative reader, the goal meeting, direction, HQ and the web agent chat.
5. **Selection by baseline ID**, not by dossier status: the published dossier stays the
   owner's narrative; current intelligence is the newest verified baseline. A rejected
   verification never becomes intelligence; a declined publication keeps verified facts.

6. **Cost, isolation and untrusted evidence as requirements**: one budget reservation per
   paid call, kept in its own holds table (the cost log stays the only record of spend), tenant- and project-bound keys with RLS and
   explicit web predicates, sensitivity filtering before any prompt or render, and repository
   and issue text treated as evidence, never instructions.

## Out of scope

- Embeddings or a vector store. SQL, full-text and tags first; embeddings only if measured
  retrieval needs them, and never as a second authority.
- Running repository code or probing private infrastructure.
- Changing live authorities: permissions, GitHub state and cost stay canonical where they are.
