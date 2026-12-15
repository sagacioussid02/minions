# Tasks: crew initiative

Each phase ships as one PR based on main (no stacked PRs). Phases 1–3 cost
$0 to run and are safe to merge before the AI phases.

## Phase 0: owner decisions
- [ ] 0.1 Answer the open questions in `design.md`: the `dependabot_patch`
      class, the default-yes window, and the tier for bookkeeping that closes
      things.

## Phase 1: model, store, capacity (no LLM)
- [ ] 1.1 `initiative/models.py`: `Signal`, `WorkProposal`, `InitiativeItem`,
      the tier and state enums.
- [ ] 1.2 Store using the 3-file pattern (`store.py`, `store_postgres.py`,
      `store_factory.py`), plus migration `00NN_initiative.sql` (tenant-scoped).
- [ ] 1.3 `initiative/capacity.py`: `has_capacity(project)` from engineer
      runs, the ready queue, budget, pause/freeze and war room. Unit tests for
      each gate.
- [ ] 1.4 Manifest `initiative:` block (enabled, max_in_flight, ready_floor,
      caps, max_usd_per_run) with defaults; `MINIONS_INITIATIVE` kill switch.

## Phase 2: signal collectors (no LLM)
- [ ] 2.1 `health`, reusing Site Sentry's stuck rule.
- [ ] 2.2 `ci`: default-branch check runs and Vercel deployment statuses.
- [ ] 2.3 `dependabot`: open bot PRs, semver delta, CI state.
- [ ] 2.4 `hotspots`: dossier hot spots verified at HEAD; `todo`, with age
      from blame.
- [ ] 2.5 `preflight`: lint and typecheck only, sandboxed, with a bounded
      error batch.
- [ ] 2.6 `docs` and `hygiene`.
- [ ] 2.7 `org`: org-health cron failures, two or more in a row with the same
      error.
- [ ] 2.8 `learning`: repeated bug and process facts.
- [ ] 2.9 Each collector has a timeout and isolated failure; signature
      stability tests.
- [ ] 2.10 `minions initiative signals <project>` prints the signals (dry-run).

## Phase 3: scoring, grounding, filing, proceed-on-silence
- [ ] 3.1 `initiative/grounding.py`: evidence ids, paths and lines at HEAD,
      issue and PR state, `premise_violations`.
- [ ] 3.2 `initiative/score.py`: the ceiling gates table and the score →
      tier mapping (pure; table-driven tests).
- [ ] 3.3 Adapters: GitHub issue filing (minions-org `work/intake.py`, new
      labels in `LABEL_DEFS`) and task plus decision (this repo).
- [ ] 3.4 Default-yes expiry in `approval/service.py` and the issue-queue
      pickup; PR-body preamble; tests that `owner` tier still escalates.
- [ ] 3.5 Dossier-refresh decisions filed as `default-yes`.

## Phase 4: AI triage
- [ ] 4.1 Manager triage prompt and structured output (frugal tier), with
      roster-aware `delegate_to`.
- [ ] 4.2 PE triage prompt with cited file excerpts (at most 5 files × 200
      lines).
- [ ] 4.3 Spend cap per run; cost recorded against the project budget.
- [ ] 4.4 Eval set: 20 labelled signal bundles from our own repos, with
      expected proposals or "nothing". Track precision (grounded and accepted)
      and the false-auto rate. Target: no `auto` on a protected path, and at
      least 70% precision.
- [ ] 4.5 `minions cron initiative [--no-dry-run]`: dry-run prints proposals
      and tiers. Daily workflow in minions-org; job type `initiative` for
      tenants.

## Phase 5: accountability
- [ ] 5.1 Outcome tracking from PR and issue events (merged, closed by owner,
      reverted).
- [ ] 5.2 On decline: learning fact plus 30-day cool-off.
- [ ] 5.3 Demotion (below 60% over 10 outcomes) and pause on revert or
      freeze; `minions initiative resume <project>`.
- [ ] 5.4 Scorecard line in the Friday digest.

## Phase 6: HQ
- [ ] 6.1 "Taken on by the crew" feed on the Crew page: tier, evidence,
      proposer → delegate, outcome.
- [ ] 6.2 Per-project scorecard tile.
- [ ] 6.3 `initiative_*` events in `lib/agent-activity.ts` (#335).

## Phase 7: drill
- [ ] 7.1 Run on `minions-sandbox` with seeded signals: a missing `/health`
      route, a red lint, a stale issue, a Dependabot PR, a TODO in an auth
      file. Expect auto, auto, default-yes, review-only, and owner.
- [ ] 7.2 Run for a week on the founder org in dry-run, then turn it on.
