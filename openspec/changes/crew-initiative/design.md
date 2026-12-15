# Design: crew initiative

## The loop

```
signals (deterministic) ─▶ triage (Manager / PE, LLM) ─▶ grounding check ─▶ score ─▶ tier
     ▲                                                                          │
     │                                    auto ─▶ ready queue ─▶ engineer ─▶ draft PR
     │                             default-yes ─▶ ask owner ─▶ 72h silence ─▶ ready
     │                                   owner ─▶ ask owner (today's path)
     └──── scorecard + learning ◀── outcome (merged / closed / reverted) ◀──────┘
```

One engine produces `WorkProposal`s. How a proposal is filed depends on the
codebase:

- **minions-org (founder):** a GitHub issue with labels, via `work/intake.py`.
- **This repo (tenants):** a task plus decision, via the task store.

Everything above the adapter is shared code.

## 1. Idle capacity (deterministic)

A project **has capacity** when all of these hold:

- no engineer run is in flight, or in-flight runs are fewer than
  `initiative.max_in_flight`, default 1;
- ready work not yet claimed is under `initiative.ready_floor`, default 2;
- the budget state is `ok`, not `warn` or `breach`;
- the project isn't paused, frozen (merge freeze) or in a live war room. A war
  room owns the project's capacity (#178).

A project with no capacity is skipped before any LLM call. Most days, most
projects cost $0.

## 2. Signals (deterministic, no LLM)

Each collector returns `Signal(source, project, signature, evidence, facts)`.
`evidence` is a list of checkable references, such as a file path and line, a
sample id, a CI run id, a PR number or an issue number. `signature` is a
stable hash used for dedupe.

| Collector | Reads | Typical proposal |
|---|---|---|
| `health` | `site_health_samples`, using the stuck rule from Site Sentry bug filing | bug: endpoint missing or failing |
| `ci` | the latest default-branch check runs and Vercel deployment statuses | ops: fix a red build or a failed preview |
| `dependabot` | open PRs by `dependabot[bot]`: semver delta, CI state, changelog URL | review: label and summarise; never merges by itself |
| `hotspots` | the dossier's hot-spots section, verified against the file at HEAD | tech debt or bug, by the PE |
| `todo` | `TODO`/`FIXME`/`XXX` lines at HEAD, with their age from blame | tech debt |
| `preflight` | the project's own lint and typecheck commands, run in the sandbox with no LLM | tech debt: a bounded batch of errors |
| `docs` | README commands vs. package scripts, broken relative links, a missing changelog entry for merged PRs | docs |
| `hygiene` | issues with no activity for 30 days, merged branches not deleted, unlabelled issues, PRs with no owner | bookkeeping: label, close as stale with a comment, delete branches |
| `org` | org-health cron failures, two or more in a row with the same error | ops, owner tier: "rotate X in repo Y" |
| `learning` | `agent_learning` facts of kind `bug` or `process` repeated three or more times | bug or tech debt |

Collectors run per project and in parallel, each with a 60-second timeout. A
collector that fails is reported and skipped; it never fails the sweep.

## 3. Triage (AI, by role)

Two short structured calls per project with capacity. The model tier comes
from the roster: the Manager is frugal (Haiku or Sonnet) and the PE is
Sonnet.

- **Manager** gets the functional and ops signals (`health`, `ci`,
  `dependabot`, `docs`, `hygiene`, `org`, `learning`), the project charter (or
  "no charter"), the open issues (to avoid duplicates) and the scorecard's
  recent rejections. It returns up to 3 proposals. Each proposal has:
  - `kind`, `size`, `title`;
  - `why_now`;
  - `evidence[]`, which must reference signal evidence ids;
  - `acceptance`: one checkable sentence;
  - `delegate_to`: a role from the project roster;
  - `predicted_paths[]`;
  - `confidence`: 0–1.
- **Principal Engineer** gets `hotspots`, `todo` and `preflight` signals, plus
  excerpts of the cited files (at most 5 files, 200 lines each). It returns up
  to 2 enhancement proposals in the same shape. Enhancements that change
  behaviour are tagged `feature` and can only be `owner` tier.

The prompts tell both roles three things:

- doing nothing is a valid answer;
- a proposal the crew can't finish without the owner is worth less than a
  smaller one it can;
- they may not restate a signal as a task without saying what done looks like.

Spend: a run stops at `initiative.max_usd_per_run`, default $0.25 per project.

## 4. Grounding (deterministic, reuses #328)

A proposal is dropped, and the reason recorded, when any of these is true:

- an `evidence` id isn't in the project's signal set;
- a cited path doesn't exist at HEAD, or a cited line doesn't contain the
  quoted text;
- a cited issue or PR doesn't exist or is closed;
- its premise contradicts the facts (`plan_grounding.premise_violations`).

## 5. Deliverability score and tier

The deterministic gates decide the highest tier a proposal can reach:

| Gate | Fails → at most |
|---|---|
| `policy.classify_item(kind, size, text)` is ready | owner |
| `policy.classify_paths(predicted_paths)` passes | owner |
| size is `xs` or `s` | default-yes |
| acceptance is machine-checkable (a test, a status code, lint clean, a link check) | default-yes |
| the project has preflight commands (manifest or autodetect) | default-yes |
| kind is `feature` | owner |
| the project has no active charter, and kind isn't `docs`/`ops`/bookkeeping | dropped |

Within that ceiling the score sets the tier:

```
score = 0.5·confidence + 0.3·acceptance_rate(project, kind) + 0.2·signal_strength
```

- `acceptance_rate` comes from the scorecard, with a prior of 0.7 until 5
  outcomes exist.
- `signal_strength` is 1.0 for a failing check or red CI, 0.6 for a lint error
  or hot spot, and 0.3 for a TODO or stale item.

A score of 0.75 or more gives `auto`, and 0.5 or more gives `default-yes`.
Anything lower is filed as `owner` tier and never proceeds on silence, so a
weak idea is never pushed.

## 6. Proceed on silence

Approval expiry (`approval/service.py`), and the issue-queue equivalent for
items labelled `minions:needs-approval` with `autonomy:default-yes`:

- Instead of `TIMED_OUT` with an escalation, the decision moves to
  `APPROVED`, with `resolved_by = "crew:default-yes"` and the reason "no
  owner response in 72h; low-risk tier".
- The issue moves to `minions:ready` with a comment.
- The PR body opens with *"Started by the crew without owner approval
  (low-risk, 72h silence). Close this PR to say no; the crew will learn from
  it."*
- Dossier refreshes are filed as `default-yes`. Their timeouts were a large
  share of the 72h losses.
- Kill switch: `MINIONS_INITIATIVE=off`, or the per-project manifest
  `initiative.enabled: false`, turns all of this off. Default-yes items then
  time out as today.

Nothing about merging changes. An autonomous PR merges only through the
existing deterministic gate:

- auto-merge opt-in;
- low risk;
- `classify_paths` passes;
- crew approval on head;
- no freeze;
- or by the owner.

## 7. Accountability

The `initiative_items` table has these columns:

- id, tenant_id, project, signature, source, kind, tier, score;
- proposer_role, delegate_role, evidence (jsonb);
- state: proposed, started, pr_open, merged, closed_by_owner, reverted, dropped;
- issue_ref / decision_id, pr_url, created_at, resolved_at.

Rules:

- **Learning:**
  - `closed_by_owner` writes an `agent_learning` fact for the proposer, "owner
    declined <kind> like <title> because <PR or issue comment, if any>".
  - The signature then cools off for 30 days.
- **Demotion:** when the last 10 outcomes for a project have an acceptance
  rate below 60%, `auto` becomes `default-yes` for 14 days.
- **Pause:** a revert or a merge-freeze trigger traced to an initiative PR sets
  `initiative.paused` on the project and emails the owner. Only the owner
  resumes it (`minions initiative resume <project>`).
- **Weekly scorecard:** a line per project in the Friday digest and on HQ:
  proposed / started / merged / declined / reverted, and spend.

## 8. Caps

These are defaults; the manifest `initiative:` block overrides them:

- at most 3 proposals filed per project per week;
- at most 1 initiative item in flight per project;
- at most 10 proposals filed per tenant per day;
- signature dedupe against open items and the 30-day cool-off;
- the per-run spend cap above, counted in the project's budget like any crew.

## 9. Where it lands

| Piece | minions-org (founder) | this repo (tenants) |
|---|---|---|
| signals, triage, scoring, store | shared `minions.initiative` | same |
| filing | GitHub issue with labels `minions:initiative`, `autonomy:*`, `type:*`, `size:*`, `crew:<role>`, `source:<collector>` | task plus decision with the same fields in the payload |
| proceed on silence | issue expiry in `work/pickup.py`, plus decision expiry | decision expiry |
| cron | `.github/workflows/initiative.yml`, daily 14:30 UTC, after the standup | tenant job type `initiative` in the dispatcher |

## 10. Planning starvation

Weekly planning in rotate mode visits one project per week. A project whose
turn is weeks away never plans, and a charterless project's turn produces
nothing.

This change keeps planning as is. Initiative runs daily on any project with
capacity, so a project that isn't planned still gets low-risk work. The
Manager's charterless kickoff proposal fixes the root cause through the normal
gate.

## Open questions for the owner

1. **Dependabot patch bumps.** Should a new manifest class
   `dependabot_patch` let the crew merge a Dependabot **patch** bump when CI
   is green and the package isn't a runtime security boundary?
   - Default off.
   - Turning it on deliberately carves an exception out of #63's dependency
     rail.
2. **Default-yes window.** 72 hours matches today's timeout. Shorter (48
   hours) moves faster; longer gives a busy owner more room.
3. **Bookkeeping that closes things.** Closing stale issues and deleting
   merged branches can't be undone from a PR. Should these be `default-yes`
   (proposed) or `auto`?
