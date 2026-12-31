# Tasks: Company Knowledge + Sprint Contract

No implementation starts until this spec has the recorded 3-way green flag
(Claude ready, Dot no open probes, Muse verified). One PR per task, based on
`main`, titles start with `knowledge <n>:`. Each PR is held for Dot's probes on
its current head and Muse's verification. Enrollment, consent, caps, cadence,
crons and settings stay as they are; the cohort is changed only by the owner or
Muse on his word.

Draft PRs #754, #756 and #757 were opened before this gate. They are frozen and
will be rebuilt against this revision.

- [ ] **0. Spec.** This change.
- [ ] **1. Cohort, switch and refresh core.** K-0, K-1, K-2 write path:
  eligibility first, scoped and authorized checkout and client, total deadline,
  content fingerprint, one-transaction commit with fence and max-version
  allocation, distinguished and redacted outcomes, JSON single-lock path,
  receipts table (new additive migration), check-evidence collector fix.
  CLI `minions intelligence refresh|show` (dry run by default, honest when
  identity or access is unknown). Medium risk: no trigger yet.
- [ ] **2. Reachable catch-up on the proposal_check tick.** Scheduler branch
  that materializes a refresh-only visit for tenants with an enabled project;
  independent handler branches; due rule, oldest-due rotation, per-visit
  count and deadline, backoff, overdue record; no proposal work or model call
  on a refresh-only visit; tenants outside the cohort unchanged. Production
  runs only for the cohort the owner sets after green. Medium risk.
- [ ] **3. Planner, first consumer (shadow).** Bounded inline refresh, scoped
  pin, labelled section with quoted values, presented ids, recursive citation
  check, server stamp on every plan, refresh status in the stamp. Medium risk.
- [ ] **3a. Source inventory (amendment, #813).** The code collector records
  `code/source_inventory:<dir>` and `code/source_inventory_index` facts
  (`observed` / `corroborated`, the analyzed SHA): covered source paths in
  three states (listed, not listed, not covered) and module-qualified
  symbols with kind and visibility, comments stripped and re-exports
  unresolved. Secret, vendored and forbidden paths are left out and answer
  unknown. Bounded at 64 KB a fact, 1 MB total, 2,000 files or 60 seconds a
  run; the planner gets the index only. It adds `query.has_path` and
  `query.has_symbol(name, path=, module=, kind=)`, and the inventory joins
  the fingerprint. No migration (facts reuse the intelligence tables).
  Medium risk.
- [ ] **3b. Existence claims need evidence (amendment, #814).** Claims carry
  an explicit intent (`symbols`, `adds_symbols`, and a new optional
  `files_intent` of create or modify); paths with no intent are not claims,
  so older plans are unchanged. Evidence: a usable pinned fact, an earlier
  grounded producer in the same plan (no cycles; a dropped producer drops
  its dependents), or the live check tied to one observed SHA with a
  tri-state file lookup and a budget of 25 file reads and 50 lookups a plan.
  A per-project `existence_claims` setting is `shadow` by default (record
  only: no drop, no deferral, nothing fed to the paid retry); only `enforce`,
  set by the owner one canary at a time, drops, and only `contradicted`
  (relied-on, proven absent) and `producer_dropped` items, after the one
  retry. A create over something that exists is `exists_conflict`, advice
  for the retry that never drops (r3; a duplicate is closed only by the
  #807 strict branch, #830). Every `unproven` sub-reason defers just the
  item and its dependents, re-checked by the lifecycle (no model call, no
  paid planning) at most 3 times in 72 hours, ending in one terminal receipt.
  Eligibility is a durable per-order receipt (separate from the immutable
  approved source) joined at refinement and every dispatch, claim and
  materialization lane; ordinary approval runs eligible orders only, a
  deferred order runs only after an explicit recorded owner acceptance or a
  grounded re-check, a dependent waits for its producer's delivery, and a
  stale re-check never overwrites an owner act (r4). A
  stale baseline needs a proven-complete compare (renames and deletions
  touched; truncated, unreadable or diverged goes live). Tests cover every
  scenario in the spec, including stub and partial implementations and the
  owner acting mid-deferral. It changes what sprint planning mints, so it is
  owner-gated: Sidd cleared it on Dec 29, and turning `enforce` on for a
  project is his setting change. Medium risk. It depends on 3a for the
  baseline path; the live-check path can land first.
- [ ] **4. Drift and retro at the terminal close receipt.** K-4. First check
  the ritual-kind and source-type constraints; an `ALTER` on an existing table
  goes to the owner. Medium risk.
- [ ] **5. Lesson state.** K-5 scoped, atomic presented/cited/applied/verified,
  decay rules. Medium risk.
- [ ] **6. Sprint contract (shadow).** K-6 recorded target and basis, category
  answers, evidence-backed N/A, merged/released/held/late. No gate. Medium risk.
- [ ] **7. Outcome contracts.** K-7, after the #747 evidence repair (A) merges.
  Medium risk.
- [ ] **8. Other consumers.** One task each: work orders, engineer and review
  context, initiative, HQ, crew room (#752), Alpha and goal meeting (#724).
- [ ] **9. Gates (owner's yes first).** Citations or the contract as planning
  gates; any live floor or cap change. High risk.
- [ ] **10. Live acceptance.** As in design.md "Acceptance". Separate from
  spec green.

## Negative fixtures every implementation PR keeps green

Unset, empty, malformed cohort; kill switch on a cohort project; two refreshes
racing; delayed worker after a newer SHA; interrupted unpromoted version;
generation bump mid-refresh; lease expiry takeover with no newer baseline;
grant revoked during collection; head moved with no newer version; re-read
unavailable; malformed switch; idle tenant never pending, resolved proposal,
tenant outside the cohort, refresh-only visit doing no proposal work,
paused/manual/weekly cadence, two tenants and failing-first rotation;
integrity error reported as failed; token in an
exception not stored; enrolled project before Beta; client for another repo;
missing grant with no fallback; skipped-only and SHA-less check runs; same SHA
with changed issues, PRs, direction or roster; unchanged content writes
nothing; citation not presented; nested foreign citation; context for another
project; stale planning context; enrolled baseline without Beta receipt;
forged model stamp; stale or contested citation; older generation refused;
terminal visit twice; retro failure not holding close; duplicate feedback
revision; late owner answer; same project name in two tenants; two PRs one
outcome; parent and subtask one outcome; unreadable outcome is unknown; N/A on
a stale fact; flagged merge not released; import-error base; base run with a
production change; test-only change weakening an assertion; single finops
receipt; (amendment) inventory path past the bound reads unknown; secret,
forbidden and vendored paths never listed and unknown to every lookup;
README, CI YAML, Java and test paths read unknown, never absent; the same
name in two modules reads unknown without a path; a commented or wildcard
export and an unparsable file read unknown; rename changes the fingerprint;
shadow by default mints today's plan; relied-on symbol absent; created file
already exists; a multi-file plan with new files and an ordered producer
(and the producer dropped); old-shape new docs, test and CI files are not
claims; a stale baseline sends changed paths to the live check; a transient
outage defers without new paid planning; a partially supported language;
a role, project or generation collision; subtask claim drops its parent;
every item dropped mints nothing; evidence recorded for an uncited claim. Every fixture
is shown failing on the
parent before it passes on the PR where that is possible.
