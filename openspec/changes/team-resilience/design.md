# Design: team resilience

## D1. The shared picture

`ProjectPicture` is a read model, rebuilt on demand from existing stores and
the GitHub client. No new table in Stage 1.

| Field | Source |
|---|---|
| `default_branch`, `head_sha`, `head_checks` (per check: name, conclusion) | GitHub client, check runs on the default head |
| `open_prs[]`: number, head, author kind (crew/person), files, checks, review state, linked decision/order | GitHub client, `issue_mirror`, `engineer_runs` |
| `failures[]`: source, item, signature, first/last seen, count | `jobs`, preflight receipts, CI check runs, fix-loop records, gate verdicts, question outcomes |
| `last_crew_merge_at`, `last_owner_action_at` | `engineer_runs`, `activity_log`, questions |
| `waiting_on_owner[]` | questions, decisions pending, gate `left_for_owner` |
| `open_concerns[]` | concern store (D3) |

Signatures reuse `incidents/signature.py` (normalize ids, paths, numbers and
times so the same failure keys the same). A CI or preflight failure's
signature is its sorted failing check or test ids, never raw output.

Every crew prompt that already receives the crew-context bundle also
receives a short rendering of the picture (at most ~40 lines): main's
health, the open PRs with their files, the top failure signatures, open
concerns. Reviewers, the fix loop, planning and the engineer all read the
same rendering. This is what makes two PRs failing the same way visible to
each of them.

## D2. Detectors are shapes, not categories

Six pure functions, picture in, findings out, no LLM, no I/O:

| Detector | Fires when (defaults) | Jan 2 cases |
|---|---|---|
| `no_progress` | approved or planned work exists and no crew merge for 72h; or a tenant project has no crew PR 48h after onboarding | F1, F3, F6 |
| `same_failure` | one signature seen ≥3 times on one item, or ≥5 times across items, within 24h | F1, F9 |
| `correlated_failure` | ≥2 open items share a failing signature, or an item's failing signature equals the default head's | F2 |
| `said_vs_did` | a claim check, PR-claims verification, sprint-close receipt or count reconciliation disagrees with its artifact | F4, F10 |
| `unconsumed_owner_input` | an owner answer, approval or grant has no later record acting on it within 1h (or its bound window) | F5 |
| `churn` | one item, question, plan or PR set is created and withdrawn/replaced ≥3 times in 24h, or ≥2 open crew PRs from one decision touch overlapping files | F8, F9 |

F7 (an escalation that hands the digging back) is caught at the offer layer
(D5): an offer must carry the diagnosis and the prepared step, so an
escalation that only says "read the comments" fails its own contract and
re-enters triage.

Thresholds are per-project settings with the defaults above, bounded so a
project cannot turn a detector off entirely. New failure kinds need no new
detector: anything that leaves a signature, a claim, an owner input or a
repeat record is already covered.

## D3. Concerns

A concern is keyed `(tenant, project, detector, signature)`. One open concern
per key; a recurrence updates `last_seen` and `count`. States:
`open → triaged → fixing | offered → cleared`, plus `handed_to_incident` when
the cause is the platform. A cleared concern that recurs reopens as a
regression, as incidents do.

Stage 1 stores concerns in the JSON/Postgres 3-file store pattern; the
migration number is requested from the owner when Stage 1 is approved.

## D4. Pausing per-item loops

While a concern is open, the loops it covers stop spending: fix rounds and
engineer retries on its items, re-asks of the same question, replans of the
same plan. Each paused loop records `paused_by_concern`. The pause lifts when
the concern clears or is declined. This replaces "each PR hits its cap
alone" with "the team stops and looks once".

## D5. Triage and the one offer

Triage runs once per new or materially changed concern, budget-capped at the
project's frugal tier. Inputs: the picture, the concern's evidence, the
relevant code or diff. Output (typed):

- `cause`: one sentence, with the evidence it rests on
- `scope`: `project` or `platform` (platform → hand to `incidents/`)
- `step`: a concrete action (an issue to file, PRs to close, a branch to
  update, a setting to propose)
- `authority`: `within_bounds` or `needs_owner`, computed by
  `settings/permit.py`, the never-classes and the risk floor, **not** by the
  model. The model proposes; the rules classify.

A `needs_owner` step becomes one offer per concern: a question with typed
options, the cause in one line, the step already prepared (draft PR, drafted
issue, list of PRs to close), and what his yes sets off. It reuses the
question and owner-answer-binding path, so an answer binds to the exact
prepared step and is consumed (closes F5 for these offers). An offer that
lacks a cause or a prepared step is rejected before it is sent.

## D6. Fix on the go

A `within_bounds` step is filed as a work-queue issue labelled
`minions:repair` and runs through the normal engineer → preflight → review →
merge gate path. Closing duplicate crew PRs and updating a crew branch are
within bounds only where the owner's settings already allow the crew to
manage its own PRs. Nothing here merges past the gate. A repair that fails
its own gate re-enters triage once, then becomes an offer.

When a concern clears, a lesson (cause, fix, the signal that caught it) is
written through `lessons/`, so the next plan and review see it.

## D7. Acceptance: the Jan 2 replay

A fixture of Jan 2's recorded state (anonymized, no tenant names) drives the
Stage 1 tests. Each row must open exactly one concern with the right
detector, and Stage 2's triage output (recorded) must propose the step shown:

| Case | Detector | Expected step |
|---|---|---|
| F1 install clash on main | `same_failure` + `no_progress` | repair issue: fix the dependency pin; pause the 76-retry task |
| F2 main fails its CI | `correlated_failure` | repair issue: fix main; pause both PRs' fix loops; re-run them after |
| F3 no CI, approved PRs stuck | `no_progress` | offer: add a CI workflow (prepared as a draft PR) |
| F4 claim vs diff | `said_vs_did` | reopen the item; reject the claim |
| F5 "merge it" dropped | `unconsumed_owner_input` | offer again with typed options, quoting his words |
| F6 new tenant stalled | `no_progress` | re-propose Sprint 0; offer if it needs his yes |
| F7 escalation without diagnosis | offer contract | triage writes the diagnosis and step |
| F8 duplicate PRs | `churn` | close duplicates, keep the most complete |
| F9 repeating questions | `churn` + `same_failure` | stop re-asking; one offer |
| F10 count / sprint-close wrong | `said_vs_did` | flag the record; hand platform cause to incidents |

Negative fixtures: a healthy project with steady merges, a project with one
flaky failure that passed on retry, and a project paused by the owner must
open no concern.

## D8. What this does not change

No new authority, no new merge path, no change to `agents/safety.py` or the
GitHub client's branch refusal, no cron or setting change in this spec PR.
