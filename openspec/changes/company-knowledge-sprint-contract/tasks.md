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
  `code/source_inventory:<dir>` and `code/source_inventory_index` facts:
  source paths and exported symbols, bounded, with secret, vendored and
  forbidden paths left out and unread symbols marked. It adds
  `query.has_path` and `query.has_symbol`, and the inventory joins the
  fingerprint. No migration (facts reuse the intelligence tables). Medium
  risk.
- [ ] **3b. Existence claims need evidence (amendment, #814).** Claims are
  found deterministically: `symbols`, `files` minus a new optional
  `adds_files`, `adds_symbols`/`adds_files`, and premise prose. Evidence
  comes from a usable pinned fact, or else the live check, where `None` is
  never evidence. The one corrective retry runs, then the item drops at mint
  as `contradicted`, `would_duplicate` or `unproven`, recorded under
  `knowledge.existence`. A plan whose every item drops takes the "nothing
  grounded" path. It changes what sprint planning mints, so it is owner-gated
  and was cleared by Sidd on Dec 29. Medium risk. It depends on 3a for the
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
receipt; (amendment) inventory path past the bound reads unknown; secret
and vendored paths never listed; unparsable file is symbols-unread; rename
changes the fingerprint; relied-on symbol absent; added file already exists;
stale fact as the only evidence; live check down never passes; subtask claim
drops its parent; project outside the cohort uses the live check; every item
dropped mints nothing; evidence recorded for an uncited claim. Every fixture
is shown failing on the
parent before it passes on the PR where that is possible.
