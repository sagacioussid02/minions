# Design: crew ships end to end

## Why a posture flip, not a rebuild

RCA #4 (Dec 21, 2026; `minions-crew-shipping-rca.md`, with the Dec 20 soul audit
`minions-soul-audit.md`) is the evidence base. Its verdict: the pipeline's middle works —
planning produces decisions, the engineer opens real PRs, the review loop computes real
verdicts, and hello-minions merged two crew PRs through exactly this path with a human
playing the merge role. The drought is at the supervision points, and every mechanism this
change needs already exists somewhere in the system:

| Needed | Already exists as |
|---|---|
| Merge verdicts | The eleven autonomy gates, computing "would_merge" in shadow (`src/minions/autonomy/gates.py`) |
| Owner consent | Manifest fields `autonomy_consented_at / _expires_at / _paused`, `autonomy_daily_cap`, freeze record (`src/minions/models/manifest.py:356-371`) |
| Protected-path guard | `protected_hits` / `risk_floor` / `scan_secrets` in `src/minions/autonomy/risk.py`; held PRs already get `minions:needs-approval` |
| Fix decisions | Founder `pr_followup` sweep (`src/minions/scheduled/pr_followup.py`) |
| Escalation at a retry cap | `pr_owner_sweep` cap → escalate path (`src/minions/scheduled/pr_owner_sweep.py:302-323`) |
| Deployed-and-verified | `post_deploy_verify` (Sidd's Dec 20 requirement) |
| Founder registry rows | The Dec 20 backfill: 5 founder projects in `tenant_projects`, parity clean |

So the design rule for this change: **no new machinery where a posture flip or a one-rule
contract fix suffices.** The four design moves are D1–D4; D5–D7 are the supporting rules.

## D1. Posture is per project, and consent is the switch (R1)

The gates' mode is today a single fleet env var (`MINIONS_AUTONOMY`: unset → shadow, `on`,
`off`). The change makes the *effective* posture per project:

- The fleet env stays the master switch and the kill switch: `off` stops everything,
  everywhere, immediately.
- A project is **live** only when the fleet allows it *and* the project's manifest carries
  consent: `auto_merge: true`, a consent record present and unexpired, not paused, not
  frozen. Otherwise the project is shadow: verdicts computed and recorded, humans merge.
- Pilot order: the minionsy tenant first (its three projects get consent records as part
  of rollout). Founder projects join per project only after R6's execution proof — and
  only where `auto_merge` is already `true` in the org YAML (aaag, sidspace, sonicrochet,
  twin). quantumanic's `auto_merge: false` is Sidd's setting, untouched.

Why per project and not a global flip: the blast radius of a bad self-merge is one
project's repo, the freeze record is already per project, and the beta's first users are
tenants — the tenant fleet proves the posture before any founder repo is exposed to it.

## D2. Draft → ready is part of the merge action (R1)

Crew PRs open as drafts (`crews/engineer.py`, `draft=True`), and a draft cannot merge.
In live mode, a gate-passing verdict performs the full action in one recorded step: mark
ready → merge → record both transitions on the run chain. In shadow mode nothing changes:
the PR stays a draft awaiting the owner, exactly as today. A PR that is gate-passing but
blocked only by the daily cap is also left as-is for the owner, with the cap as the named
reason — it is not marked ready speculatively.

## D3. Fix decisions target the existing branch (R2)

The founder `pr_followup` pattern files a fresh decision whose work lands in a *fresh PR*
(its header says why: every change audited through the normal pipeline). For CI failure
that stays the pattern. Changes-requested is different in one respect that decides the
design: the acceptance cycle is *the same PR* reaching merge — the review conversation,
the requested changes, and the fix belong on one PR, and ts-tally #3 is the live instance
waiting on exactly that. So the fix decision for changes-requested references the PR and
instructs the engineer to push to the PR's existing branch.

Two guards keep this from becoming a loop: the fix decision is a *distinct* decision
record linked to the PR (so the one-run-per-decision rule in `execute_approved` does not
terminal it, and its own run is auditable), and at most one fix run per PR is active at a
time — a second changes-requested review waits for the active fix instead of filing
another decision.

## D4. Identical consecutive skips burn the retry budget (R3)

`pr_owner_sweep` increments `followup_attempts` only on non-skip outcomes — deliberately,
so a transient skip doesn't burn budget. The RCA shows the cost: a *permanent* skip
(grounding refusal, preflight apply failure, stale anchor) never advances the counter,
never reaches `max_retries_per_pr` (3), and the escalation written for that case never
fires. Counters observed repeating (#0/3, #1/3 across days) are this rule working as
written.

The fix keeps the intent and closes the hole: the record gains `last_skip_reason` and
`consecutive_identical_skips` beside `followup_attempts`. A skip whose reason equals the
previous sweep's increments the consecutive counter; at the cap the sweep takes the
*existing* escalation path (owner question/incident naming the PR and the reason) and
stops. Any different reason, and any non-skip attempt, resets the consecutive counter —
so transient variety still doesn't burn budget, and only a genuinely stuck PR escalates.
Retry state lives on the engineer run record (where `followup_attempts` already persists),
so it survives sweep restarts by construction.

## D5. Skip reasons are structured, and HQ reads the same record (R4)

BP-3's defect is invisibility, not the skip itself: `execute_approved` exits with prose
("refined tasks already claimed or complete") and the sweep's summary aggregates to
"skipped 3". The change gives every skip exit a reason code + detail (blocking question
id, task state, existing run id) recorded on the run outcome — the same record HQ already
reads for run state. HQ's sprint surface renders a task in a blocked state as blocked with
that reason. One record, two readers: no second derivation of "why" (the RCA #3 rule —
canonical predicate, local scope — applied to ourselves).

## D6. The founder budget floor is arithmetic, not generosity (R5)

Planning throttles a founder project at 80% of its weekly cap. At $0.50–$1.00/week the
throttle binds before one planning + scrum + execution cycle completes — the project is
starved by arithmetic, not by judgement. $3.00/week ($13.00/month) is sized as *one full
cycle with headroom under the throttle*, not as a spending increase to celebrate: five
projects ≈ +$45/month worst case, and every other cap (per-project sandbox, daily merge
cap, the throttle itself) still binds above it. Exact edits, all in
`minions-org/projects/`: `weekly_budget_usd: 3.00`, `monthly_budget_usd: 13.00` in
`aaag.yaml`, `quantumanic.yaml`, `sidspace.yaml`, `sonicrochet.yaml`, `twin.yaml`.

## D7. Founder posture waits for the execution proof (R6)

The Dec 20 flip set the org fleet to enqueue-only; its worker fences all claiming
(`scheduled/worker.py`), and the tenant sweep fences identically where execution is not
allowed (`scheduled/tenant_execute.py`). Founder execution must therefore come from the
minions fleet's tenant sweep, which enumerates projects from `tenant_projects`
(`list_tenant_projects`) — rows the backfill created on Dec 20. What is *not* yet proven
is the decision side: whether founder decisions are visible to the tenant decision store
the sweep executes from. The spec makes the proof a validation scenario and the gap, if
found, a blocking task — founder live posture (D1) is gated on it, the tenant pilot is
not.

## Risks and mitigations

- **A self-merge breaks something.** Mitigations already in the design: protected paths
  park unconditionally (auth, payments, CI, deps, infra, migrations, secrets); risk floor
  and secrets scan are gates, not advice; a *deferred* gate (data not yet existing) blocks
  a real merge even though it wouldn't block a shadow verdict (`autonomy/gates.py`
  header); `autonomy_daily_cap` (default 10) bounds merges per project per day;
  `post_deploy_verify` watches the result, and a bad merge freezes the project's autonomy
  with only the owner able to lift it; `MINIONS_AUTONOMY=off` is a fleet-wide kill switch.
  Rollout order (tenant pilot → founder per project) bounds the blast radius while the
  posture earns trust.
- **Runaway retries / fix loops.** One active fix run per PR (D3); fix decisions are
  distinct auditable records, not silent re-runs; identical-skip escalation (D4) converts
  an infinite silent retry into one owner question at the cap; the open-PR cap in
  `execute_approved` still throttles new work while old PRs are unresolved.
- **Spend.** Live posture creates no new spend paths: planning and execution costs are
  unchanged, the merge itself is free, and `post_deploy_verify` already runs. The founder
  floor (D6) is the only new money: ≈$3/week/project, capped, throttled, and visible in
  the run-level spend detail shipped Dec 20 (#564).

## Deliberately not in this change

- **Engineer context budget / verification flip (BP-4).** The 6-file × 3,000-char context
  cap and `MINIONS_ENGINEER_LOOP` staying in shadow are real quality limits — the
  wrong-export PR is their Exhibit A — but they are a quality change, not a posture
  change, and R1's gates consume review + CI as they are. Separate change.
- **Founder approvals (BP-6).** ~25 items wait on Sidd's bulk pass. This change executes
  approved decisions; it does not manufacture approvals.
- **The Truth Engine and #553** — later, per the proposal's out-of-scope list.
