# Crew lead loop: the PO owns the outcome

## Why

The work-orders change (#626–#636) made sprint items concrete and
checked them against the repo before issue, at PR time, and again on
`main` after merge. The floor change (#637–#651) gave every sprint a
window, a delivery floor, automatic replans, and owner feedback the
next plan must consume. The pieces of a working loop now exist. The
loop still does not run like one, and the owner named why (Dec 25,
2026):

> "I like the way you handle this: check the project + find the rca or
> feature or bug + do the coding + put a PR and merge it on your own
> if that's approved + check what's landed and is it adding value.
> You already do this efficiently. What's missing in my minions that
> it has to go through a rigorous engineering and 100s of PRs? You
> should know this and make minions work similarly."

Muse's diagnosis, from the soul-problem discussion (Tasklane,
Dec 24–25, 2026), in the order this change answers it:

1. **No accountable owner per outcome.** The crew is a committee of
   stateless runs — PO, PE, manager rituals — and nobody owns "this
   project shipped this week" the way one worker owns a task
   end-to-end. Learning rows now feed planning (#643) and the PO
   replans blocked orders (#645), but ownership is still diffuse:
   when a sprint lands below floor, the floor record says so and no
   named role answers for it.
2. **Gates sit inside every step because after-the-fact reporting
   can't be trusted.** Muse works under boundary gates instead:
   authorize scope once (a grant), act freely inside it, verify the
   result, report exceptions. Minions already owns a boundary kernel
   — `settings/permit.py:may()` with saved consent (#577) — but plan
   approval still defaults to a per-plan owner click, and the one
   auto-approval posture that exists (`within_policy`) excludes all
   feature work, so in practice every real plan waits on the owner.
3. **The crew's loop closes at activity; the named loop closes at
   value.** Floor accounting (#642) and KPI close reports (#640) are
   the first outcome metrics, and the feedback gate (#648) forces the
   next plan to consume owner feedback — but nothing yet forces the
   next plan to consume the *floor result itself*: a sprint can close
   below floor and the next plan can be written as if it hadn't.
4. **Loop latency.** A fix loop that closes in one sitting learns; the
   crew's crosses cron cycles and owner queues. The floor is only
   evaluated at close, so a sprint trending below floor is discovered
   when nothing can be done about it. The replan (#645) steers when
   an order *blocks*; nothing steers when the sprint is simply
   *short*.

**Key decision (Sidd, Dec 25, 2026): the crew lead is the project's
Product Owner.** No new persona. The per-project PO — the existing
role that owns planning, `po_judgment` replans and escalation
rulings, and owner questions — gains outcome accountability and,
under an owner-set mandate, bounded authority. The manager keeps
rituals; the tech lead keeps engineering quality. What is new is the
accountability and the authority, not a role.

## Amendment #2 — Dot's independent review + Claude's code-checked reply (Dec 25, 2026)

This change was amended a second time to fold in BOTH Dot's
(ChatGPT's) independent review of #655 + #662 (Tasklane task
927b0490, comment 487e70ae, Dec 25, 2026) AND Claude's
code-checked reply to Dot (same task, comment 59e3a9e9,
Dec 25 13:47 MST, read against the code at 0b454e9). Dot's review
is distinct from Claude's two red-teams, kept in Dot's priority
order (P0 fencing and actual-diff scope first); Claude's reply
converges with Dot in most places but refines the mechanisms
against the actual code — what already exists, where the real
gap is, and smaller fixes that reuse existing mechanisms. Where
the two still differ, design's "Converged / still open" note
names the disagreement and which position this spec takes. The
substance lands as design D11–D20 and tasks 17–28. Headline
consequence: **Phase B is not release-ready until the Phase B
acceptance battery (design D20, task 28) passes, including
Claude's three holds as gating preconditions.**

## What changes

- **The PO owns the sprint outcome (Phase A).** A per-project,
  per-sprint **lead record**: the PO's committed floor, running
  in-window status, the decisions the PO took (replans, steering,
  escalations), and a close assessment. Written as an activity record
  by the sweeps that already visit the sprint, displayed in HQ next
  to the floor line — a display of a record, never a recomputation.
  When a sprint closes below floor, the lead record names the PO as
  the owner of that result.
- **The value check gates the next plan (Phase A).** Planning gains a
  close-evidence block — the prior sprint's floor verdict and counts,
  its KPI deltas, its `sprint_review` state, its lead close
  assessment — and a consumption rule in the family the audit,
  feedback, and KPI rules already established: a below-floor result
  must be answered by an order or an explicit PO response in the
  plan, or the plan takes its one corrective retry and then carries
  the failure stamped, visibly, never silently dropped. (The KPI and
  feedback instances of this pattern already shipped in the floor
  change; this adds the floor-result instance and the combined
  block. It does not duplicate them.)
- **In-window steering (Phase A).** The floor sweep already visits
  in-window sprints. On those visits the PO checks the trend: past
  the window's midpoint with the basis count under half the target,
  the PO may add one smaller, gate-passing, in-scope order (caps:
  one steering addition per sprint) or record a below-floor-trend
  exception on the lead record — visible to the owner immediately,
  not at close. Blocked orders keep the #645 replan path, unchanged.
- **Boundary authorization: the mandate (Phase B, opt-in per
  project).** The owner sets a standing **mandate** in the project's
  saved settings: scope paths, a per-sprint budget cap, an optional
  floor-target override, and reliance on the saved merge consent.
  Inside an active mandate, a sprint plan that passes every plan-time
  gate, consumes the value check, stays in scope and within the cap,
  and commits the floor is auto-approved by the PO under the mandate
  — stamped as such on its Decision Record — feature work included.
  The owner sees **exceptions only**: below-floor trend or close,
  scope/NOT violations, budget breach, high-risk plans, post-merge
  check failures. A pause on the mandate suspends it at the next
  check; everything falls back to the project's underlying postures.
  Outside mandate mode, nothing changes.
- **The lead's memory is derived only (red-team 1).** The lead
  record is assembled from records — the floor record, the learning
  rows (#643), `sprint_review` answers, and post-merge check
  results (#634). The lead reads that memory; it never writes prose
  into it. A lead that writes its own memory would rebuild the
  fabricated-evidence problem inside the crew.
- **The lead's I/O contract (red-team 1).** The lead's only inputs
  are the floor record and the KPI delta. Its only outputs are
  orders, replans, and floor-waiver *proposals*. The lead may read
  value signals but never scores value: value is owner thumbs
  (`sprint_review`) plus post-merge checks staying green.
- **The mandate revokes itself (red-team 1).** The mandate suspends
  automatically on any of: a post-merge check failure, an
  API-guard or NOT violation, or a thumbs-down repair. The project
  drops back to owner merges until the owner re-grants.
- **Deterministic gates ARE the boundary (red-team 1, explicit).**
  The plan-time gates, the API-surface guard, NOT/scope, the
  work-order checks, the assertion guard, the secret scan, and CI
  stay — they are the boundary. What relaxes under a mandate is
  committee steps only: stacked LLM reviewers, per-item owner asks,
  and review→repair hops across cron cycles.
- **Latency (red-team 1, converged in D15).** Single-session
  dispatch→merge is a measured target, not a promise; crew
  review adds a repair round only when a deterministic gate or a
  person asks. Dispatch→merge time per order is measured on the
  floor record, and nothing relaxes to hit the number.
- **Headline metric.** Crew merges on user projects. (It was 0 for
  ts-tally before #650; that number is the test of whether this
  initiative landed.) The lead record also carries owner touches
  per merged PR — every ask, label, and hold counts — target ~0.
  **Amended (Dot P2, converged with Claude):** the raw merge
  count never stands alone — headline merges AND owner-touches-
  per-merge are paired with post-merge-clean merges, owner
  thumbs per sprint, and the blocked/abandoned denominator, so
  splitting work into trivial PRs cannot game it (design D19).

- **Fencing (Dot P0, converged, design D11).** What already
  exists: merges re-validate kill switch / project freeze / live
  consent / permit before every GitHub write
  (`__main__._stop_check`), and the two-write protocol re-reads
  head SHA/CI/approval. The real gap: `_merge_permit` never reads
  the mandate, so mandate revocation alone stops nothing. Fix:
  pause/auto-revocation is recorded as the mandate's own state
  on the mandate record; `_merge_permit` reads it only for PRs
  whose sprint was auto-approved under that mandate
  (revoked/paused → merge goes to the owner, reason
  `mandate.revoked` / paused equivalent), and dispatch reads
  the same field — no new order dispatches while
  paused/revoked; in-flight runs finish their PR and are fenced
  at merge. The red-merge freeze (`autonomy_frozen_at`) is not
  written by mandate pause/revocation. Acceptance: mandate
  paused + consent live + low-risk green PR must NOT merge.
- **Actual-diff scope (Dot P0, converged, design D12).** What
  already exists: PR-time scope compares the real diff
  (`scope_mismatch`, `protected_paths`, risk floor); Dot's
  protected-file regression is already refused — keep it as a
  pinned regression test. New work: real diff vs mandate
  `scope_paths` at every review pass; scope required with NO
  implicit whole-repo; for mandate-covered PRs, missing recorded
  scope FAILS (closing the `gates.py` low-risk/no-files pass,
  joined with the no-work-order escape).
- **Per-run budget reservations (Dot P1, converged, design
  D13).** Concurrency is TWO lanes (the shared `minions-cron`
  concurrency group + `execute_expedited`), not N agents. Each
  run reserves a fixed per-run worst-case ceiling (incl.
  retry/repair) against the sprint cap, reconciled to actuals at
  run end, through the same store for both lanes, reusing the
  `MergeSlotStore` claim/attempted/release/reconcile pattern;
  an unreadable cost source refuses.
- **Limbo, async gates, frozen commitments, value gate, owner
  note (Dot P1, converged, designs D8/D14–D17).** Limbo's stall
  cause is the refusal reason `merge_and_tell` already records,
  bounded by half the remaining window, at most one day;
  single-session dispatch→merge is a measured target, not a
  promise, with the merge sweep resuming pinned to
  `reviewed_head_sha` and nothing relaxing to hit the number;
  target + basis + grant revision freeze per sprint at approval;
  a `floor_response`/`kpi_response` counts as green ONCE — a
  second consecutive response-only below-floor answer is stamped
  and goes to the owner; the owner note is LIGHTENED to NOT
  paths compiled onto the sprint's open work orders (no
  cancellation/acknowledgement machinery — this replaces Dot's
  heavier constraint-revision design).
- **Lead record, inventory, metrics (Dot P2, converged, designs
  D1/D18/D19, inventory items 26–30).** Decisions are structured
  events emitted by the deciding code, with provenance; the
  close assessment is a template rendered from floor verdict +
  KPI deltas, not authored prose; the inventory states the
  removed pre-dispatch veto plainly (off for routine work, a
  short default-yes hold ONLY for unfamiliar scope) and covers
  alert delivery and always-visible audit history — exceptions-
  only applies to alerts, not history; metrics are paired as
  above.

**Phase B precondition (met).** Phase B builds do not start until
the floor holes Claude's red-teams named are fixed. They are, all
merged Dec 25, 2026: replan check-dropping #659, waiver explicit
choice #657, floor record counts #660, merged-needs-checks #661,
owner-only next-plan close #658.

## Impact inventory

*Required by Sidd (Dec 25, 2026): every existing feature or flow this
change touches, every gate, ask, or ritual it relaxes, bypasses, or
removes, and anything it obsoletes — with what replaces it. Headline:
**nothing is removed or obsoleted product-wide.** Mandate mode is
opt-in per project; outside it, behaviour is today's. Inside mandate
mode, two owner touchpoints are bypassed — items 1 and 2 — each with
its replacement named.*

### Relaxed or bypassed — inside mandate mode only

1. **The owner's per-plan approval click.** Today:
   `permissions.sprint_plans` defaults to `owner_approves`; the owner
   approves each sprint plan's Decision Record in HQ, and the
   `execute_approved` sweep runs what was approved. In mandate mode,
   a plan meeting every mandate term is auto-approved by the PO and
   stamped "approved under mandate" on the same Decision Record.
   *Replaced by:* the mandate itself (owner-set, recorded in the
   settings change history, pausable in one click), the exceptions
   surface (item 8), and the sprint's floor record + `sprint_review`
   at close. *Flagged widening:* the existing `within_policy` posture
   auto-approves only plans with **no feature work** within budget;
   mandate mode auto-approves feature work too, under stricter terms
   (all plan-time gates green, value check consumed, in scope,
   within cap, floor committed, no high-risk order). This is the
   deliberate point of the change, stated plainly so it is not
   mistaken for a quiet loosening.
2. **Merge asks for mandate-covered PRs.** Today: a merge-ready PR
   files a `merge_pr` owner question with reminders (#611), shows on
   HQ's "ready for you to merge" line (#622), and the ask is
   suppressed/resumed around unanswered change requests (#624). In
   mandate mode, while the saved merge consent the mandate relies on
   is active, covered PRs merge through the crew-ships two-write
   protocol (#585) instead of asking. *Replaced by:* the protocol's
   own rechecks (CI, approval, head SHA), the post-merge work-order
   re-checks (#634), and exceptions — a PR the protocol cannot merge
   still surfaces to the owner. When consent lapses or is paused, or
   outside mandate mode, asks file exactly as today. (Checked: floor
   accounting's "merge ask delivered" readiness signal already has a
   merged-basis path for crew-merging projects; no change needed.)
3. **Routine owner-question volume and notification digests.** In
   mandate mode, questions the mandate already answers (in-scope,
   in-budget, non-high-risk plan and merge steps) are not filed, so
   the question digest emails (#625 format, #623 tenant routing)
   carry exceptions only for mandate projects. *Replaced by:*
   exception questions plus the lead record. No question kind is
   removed; `merge_pr`, `floor_waiver`, and `sprint_review` keep
   their owner-only, never-PO-judged, never-deadline-defaulted
   semantics everywhere.

### Touched, not relaxed

4. **The permit seam.** `settings/permit.py:may()` and
   `scheduled/weekly_planning.py:_plan_permit` gain mandate facts and
   a mandate branch for `run_sprint_plan`. Every existing branch
   keeps its semantics: `owner_approves`, `within_policy`,
   `merge_pr` (high risk always comes to the owner, consent rules
   unchanged), `file_issue`, and `approve_direction` (always the
   owner's; a mandate never covers direction).
5. **Floor target resolution.** `sprint_audit/floor.py:floor_target`
   gains the mandate's owner-set override at the plug-in point its
   own docstring names. Defaults (1 for a first sprint, 2 after) are
   unchanged without a mandate.
6. **Planning rules.** `crews/planning.py` gains the value-check
   consumption rule (Phase A, all projects) in the existing
   retry-then-stamp family alongside the audit, feedback, and KPI
   rules. No existing rule is removed or weakened; the KPI and
   feedback rules are built on, not duplicated.
7. **The close and floor sweeps.** They gain the lead-record write
   and the in-window steering check on visits they already make.
   No sweep cadence changes; nothing they do today stops.
8. **HQ surfaces.** The project page's sprint section displays the
   lead record beside the floor line, and the settings page gains
   mandate controls (`web/lib/settings-input.ts` change kinds,
   `/api/settings`). Additive display of records only — no web-side
   recomputation, per the one-source-of-truth rule. The Decisions
   surface still shows every plan; mandate-approved plans carry
   their stamp there.
9. **PO judgment.** `questions/judgment.py` is unchanged in scope:
   the PO judges what it judges today. The lead record *records*
   PO decisions that already exist (replans, escalation rulings);
   in mandate mode it additionally records plan auto-approvals. No
   question kind becomes PO-judged that is not today.

### Checked, untouched

10. **Owner plan approval outside mandate mode** — unchanged; the
    default posture remains `owner_approves`.
11. **Sprint approval Decision Records** — not obsoleted. Every
    sprint still has one; mandate mode changes whose approval is
    recorded on it (the PO's, under the mandate, stamped), not its
    existence. Execution by the `execute_approved` sweep is
    unchanged.
12. **Scrum and planning rituals** — the manager's rituals are
    unchanged; this change adds no ritual and removes none.
    (Ritual learning capture was already changed by #643, not here.)
13. **Blocked-order owner questions** — the "Edit the plan so…"
    class was already replaced by the #645 replan in the floor
    change; this change does not touch that settlement.
14. **The two-write merge protocol and autonomy gates** (#566/#585,
    `autonomy/gates.py`, `autonomy/merge_slot.py`) — untouched.
    Mandate mode routes merges through them; it never bypasses them.
15. **Work-order plan-time gates** (symbol, executability,
    completeness; #626–#636), **the scope/NOT gate** (#632/#633),
    and **post-merge re-checks** (#634) — untouched. Mandate
    auto-approval requires the plan-time gates green; it never
    waives them. Post-merge check failures are an exception class.
16. **Issue auto-filing policy** (`may()` `file_issue`,
    never-auto-approve classes) — untouched.
17. **The task-10 pilot allowlist** (`MINIONS_PILOT_ALLOWLIST`) —
    untouched, and the two designs are not merged. The mandate pilot
    and the task-10 pilot may be the same project; where both apply,
    both must permit (the allowlist gates live merge enablement, the
    mandate gates plan auto-approval).

### Added

18. **One question kind: `mandate_exception`** (Phase B) — filed
    only when an exception needs an owner *decision* (the other
    exceptions are record entries the owner reads). Owner-only:
    never PO-judged, never deadline-defaulted, like `merge_pr` and
    `floor_waiver`. No existing kind is removed or repurposed.

### Added by Claude's red-teams (Dec 25, 2026) — items 19–25

19. **The owner's approval-note channel is removed under a
    mandate (b.1).** #601 made the approval note binding — the
    engineer prompt says it wins over the plan text — and under a
    mandate nobody writes one; the owner's only channel into a
    running sprint would become `sprint_review`, which arrives
    after the sprint. *Replacement:* an HQ note field on
    auto-approved plans. The note narrows scope only and binds
    like #601's approval note. *(Lightened in amendment #2,
    design D17: the note is compiled into NOT paths on the
    sprint's open work orders — no constraint-revision or
    acknowledgement machinery.)*
20. **The approval notification (b.2) — suppressed under a
    mandate.** Auto-approval today still fires the approval
    notification (`resolve(..., notifier=notifier)`). **Decision:
    the mandate suppresses the routine approval notification;
    exception notifications still go out.** Stated here so the
    suppression is a listed change, not a side effect.
21. **Holds and conflicts as owner merges (b.3).** Holds (a.2) and
    merge conflicts (a.1) that today become owner merges are
    touched behaviour and are listed here: under a mandate they
    route through the exception/conflict protocol in design D6/D8
    instead of silently becoming the owner's work.
22. **`waiting_on_owner` / "ready for you to merge" display
    (b.4).** Once asks are suppressed, covered PRs drop out of
    HQ's "ready for you to merge" line (#622) and out of
    `waiting_on_owner`. Floor accounting needs no change, but its
    HQ display reads differently; that display change is part of
    this change.
23. **Consent renewal is mandate renewal (b.5).** Item 14's
    "consent flow untouched" stands mechanically, but in effect
    the consent's 30-day expiry now turns off plan auto-approval
    too, not only merges. The mandate inherits consent's 30-day
    expiry; a pre-expiry owner reminder is required (design D4).
24. **Lead record vs learning rows: one writer per fact (b.6).**
    Replans and outcomes are not written into both. The learning
    rows (#643) own learned facts; the lead record owns the
    sprint's commitment, decisions, and exceptions, and reads the
    learning rows where it needs them. One writer per fact; the
    other reads.
25. **Budget-throttle planning skips surface as exceptions
    (b.7).** A mandate project's planning skipped as throttled
    (`status="throttled"`, at 80%+ of budget) is a lead-record
    exception entry, not a silent skip.

## Out of scope

- New personas or roles; the manager's rituals; the tech lead's
  remit. The lead is the PO (Sidd's decision, above).
- HQ redesign. The exceptions surface reuses the existing question
  and decision surfaces plus the lead record's display.
- The task-10 pilot's allowlist mechanics (item 17).
- Making the planning scheduler fire on the settings cadence
  (already out of scope in the floor change; unchanged here).
- Any change to merge consent itself: the mandate *relies on* the
  saved consent record (#577) and its 30-day renewal; it does not
  fork or extend it.

### Added by Dot's independent review, converged with Claude's reply (Dec 25, 2026) — items 26–30

26. **The pre-dispatch veto opportunity is removed under a
    mandate — stated plainly (Dot P2, converged).** Silent
    auto-approval erases the owner's chance to veto a new feature
    *before* dispatch. The post-approval scope-narrowing note
    (item 19, lightened in D17) is **not** equivalent to that
    veto, and this inventory does not present it as such. The
    veto stays OFF for routine work (Claude's position, adopted);
    the only hold is item 30's. *Mitigation, not replacement:*
    the always-visible audit history (item 29) and exception
    alerts (item 27) — exceptions-only applies to alerts, not
    history.
27. **Exception/revocation alert delivery, retry, and dedup.**
    Exception and auto-revocation alerts are a delivery problem,
    not just a record: delivery, retry on failure, and
    deduplication are specified (design D18/D6 amendment), so a
    recorded exception the owner never sees does not count as
    surfaced.
28. **Exception action permissions.** Who may act on each
    exception class (acknowledge, re-grant, dismiss, intervene)
    is part of this change: `mandate_exception` stays owner-only
    for decisions; no exception action becomes PO-judged that is
    not today.
29. **Always-visible routine audit history.** Exceptions-only
    *alerts* do not mean exceptions-only *history*: routine
    mandate actions (auto-approvals, merges, reservations,
    steering) remain always visible in the audit/lead history,
    and visibility never depends on GitHub labels the owner may
    lack access to.
30. **Pre-dispatch hold ONLY for unfamiliar scope (converged).**
    Off for routine work. A short default-yes hold — the
    `initiative/proceed.py` pattern — applies ONLY for unfamiliar
    scope (paths no merged PR has touched), with its window
    bounded by the sprint. It is not a routine gate.
