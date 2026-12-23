# Merge-path census — crew-ships-end-to-end task 5 (blocker B1)

*Built by exhaustive grep over `src/` for `merge_pull_request` (the GitHub
client's only merge method) and for direct calls to GitHub's merge endpoint,
at the task-5 branch point. The repo convention (see
`src/minions/github/reconcile.py`) is that the set of modules calling
`merge_pull_request` does not grow; this census is the checklist a future
call site must be added to before it ships.*

**Classes.** *Crew* = gated by saved-settings consent + the fleet kill
switch (`MINIONS_AUTONOMY=off`) + the per-project freeze. *Owner-approved* =
the owner personally approved the exact ask; gated by the kill switch + the
freeze, **not** by crew consent (the owner is the approver, not the crew).

## Merge callers

| # | Call site | Class | Gates before the merge write | Stop-proof (tests) |
|---|---|---|---|---|
| 1 | `src/minions/autonomy/act.py` — `merge_and_tell`, called only from `autonomy/review.py` (`shadow_pass`) when the eleven gates in `autonomy/gates.py` return `merge` | crew | Fleet mode must be `on`; gate 7 freeze; gate 8 autonomy: consent must read `active` through the task-5 interface — only a **saved** active record produces that value (`ConsentRead.gate_state` collapses derived-active to `derived` and a failed store read to `unreadable`); settings permit (`may(settings, "merge_pr")`) re-checked in the pass; merge pinned to the reviewed head SHA (`sha=pr.head_sha`) | `tests/test_consent_fail_closed.py`: saved-active merges in live mode; derived / unreadable / missing / expired / paused never merge in live mode and the read state lands on the run record (`consent_read_state`); kill switch (`mode="off"`) stops it. `tests/test_autonomy_act.py`, `tests/test_autonomy_gates.py`: gate, cap, pin and lost-response behaviour |
| 2 | `src/minions/scheduled/pr_review_loop.py` — the review-loop merge (`run_pr_review_loop`, `allow_merge=True`; the founder `pr-review-loop` cron) | crew | **Named finding (a) — resolved in task 5.** Before: gated only by the settings permit, *not* by `MINIONS_AUTONOMY`, and merged *without* a `sha=` pin. Now: `_merge_permit` re-reads settings through the saved/derived/unreadable interface immediately before the merge and refuses unless the record is **saved** (and refuses outright when the store is unreadable or the project is frozen); `MINIONS_AUTONOMY=off` replaces the permit with a kill-switch refusal; the merge call pins `sha=` to the reviewed head (`head_sha or record.reviewed_head_sha`) | `tests/test_consent_fail_closed.py`: merges pinned to the reviewed SHA with a saved record; kill switch stops it (`merge_refused_by == "autonomy.kill_switch"`); unreadable store stops it and records `unreadable:unreadable`; paused (revoked) saved consent stops it. `tests/test_settings_merge_paths.py`: saved settings decide outcomes on this path; derived-only founder projects no longer merge |
| 3 | `src/minions/scheduled/pr_review_loop.py` — `merge_dossier_pr`, called from `sweep_dossier_prs` | owner-approved | **Named finding (b) — classified owner-approved in task 5.** The decision is an owner-approved ask naming the PR, head and file; the merge re-checks all three (approved status, PR open, head unchanged, PR changes exactly the dossier file), pins `sha=head_sha`, honors the freeze — and, added in task 5, the fleet kill switch (`sweep_dossier_prs` reads `MINIONS_AUTONOMY`, or takes `kill_switch_off=` explicitly). Crew consent is **not** consulted, by design | `tests/test_consent_fail_closed.py`: kill switch (explicit and via env) stops it with a `waiting` outcome; with the switch not off it merges with no crew consent anywhere. `tests/test_dossier_pr.py`: approval / head / file / freeze stop-proofs |

Not callers: `src/minions/github/client.py` *defines* `merge_pull_request`
(the only method that calls GitHub's `PUT /pulls/{n}/merge`); the second
client class in that file deliberately has no merge method.
`autonomy/conflicts.py` never merges a PR — conflict resolution queues an
engineer decision that pushes a commit to the PR's own branch — but it is a
live action governed by the **same** consent as the merge path (D1), so it
is censused here as a consent consumer: `handle_conflicts` takes the same
`ConsentRead`, records `consent_read_state` on the run record, and resolves
live only on a saved active read with the fleet switch on and no freeze
(`tests/test_consent_fail_closed.py`: revocation, derived and unreadable
reads, and the kill switch each stop it). Test doubles in `tests/` are not
production paths.

## Pre-flip posture census

Every project manifest in this repo (`projects/*.yaml`, read with no saved
settings store — the state this repo can prove), evaluated under the task-5
rules with the fleet switch hypothetically `on`:

| Project | Tenant | Settings source | Consent read | Derived merge permission | Effective posture |
|---|---|---|---|---|---|
| Demo | founder (none) | derived | active (derived) | crew_low_medium | **shadow** |
| demo_two | founder (none) | derived | active (derived) | crew_low_medium | **shadow** |
| demo_three | founder (none) | derived | active (derived) | crew_low_medium | **shadow** |
| demo_four | founder (none) | derived | active (derived) | crew_low_medium | **shadow** |
| demo_five | founder (none) | derived | active (derived) | crew_low_medium | **shadow** |

This is the founder derivation exception made visible: every founder
manifest derives *active* consent and `crew_low_medium` unconditionally
(`settings/derive.py`), which under the old interface read as live consent.
Under the saved-only rule all five are shadow, because none has a saved
record here.

**Live today: zero projects.** No project in this repo — and, by the same
rule, no tenant or founder project whose settings live outside this repo —
is live under the new rules until it has (1) a readable **saved** settings
record with active consent and (2) the task-10 pilot enablement
(`MINIONS_AUTONOMY=on` on the tenant fleet plus the one-project
`MINIONS_PILOT_ALLOWLIST`, deliberately *not* part of task 5). Exactly one
project — the disposable pilot named in task 10 — would be live once both
exist; any other project reading as live before that is a defect, not a
configuration.
