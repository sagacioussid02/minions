# Tasks

- [x] A1: spec and narrow release-resolver regression fix; tests for exact yes,
  conditional, wrong scope/decision/actor, conflicting, stale and nonregression
  for independent verified/drained paths, every legacy bare affirmative, and
  actionable scheduler blocker for a non-release answer. Claude/Muse independent review.
- [x] A2a: dark typed episode/command and acceptance-store contract, tested with
  a locked in-memory reference implementation. Scope, revision CAS, replay and
  two-total/one-crew cap; no production fallback, migration or entrypoint.
- [x] A2b1: dark persistent acceptance ledger and locked transaction; strict
  RLS, immutable binding and acceptance rows, authority before replay/CAS,
  bounded-chain integrity, final slot reserved for answer/reply. Test native
  PostgreSQL races and refusal; coordinate migration number at merge gate.
- [ ] A2b2a: neutral existing-question projection + acceptance append in one
  transaction; exact cursor and stored projection checks, rollback if either
  write fails. Never let a typed projection authorize a legacy release.
  No active binding or public route.
- [ ] A2b2b: trusted new canonical filing and real grant/actor/target resolver
  rechecked under row lock/RLS; database legacy-writer fence, explicit
  withdrawal/invalidation and legacy sweep/entrypoint compatibility. All
  must be proven before any active binding. Task/PR scope requires actual
  T-2 epoch/revision. Do not invent bindings for legacy rows.
- [ ] A2c: wire the actual authorized shared answer/clarification command and
  linked fresh-question lineage; scoped next answer path for conditional text;
  clear stale approval only on authorized revision. No new display or effect
  until producer proof and review. Preserve existing other answer paths.
- [ ] A3: append-only effect receipt storage with scoped constraints/RLS and
  dual backend contract; no fabricated legacy effects. Review before producers.
- [ ] A3b: wire close release actual durable planning consumer first; local
  atomic effect + receipt or external claim/reconcile; later consumers require
  their exact T-2/K-5/T-6 proof. Test loss/restart/concurrency, then canary.
- [ ] A4: Decisions projection, then Crew Room read-only timeline when R-1
  exists; no mock effect, stale and inaccessible receipts never shown as success.
- [ ] **A5 (amendment, Dec 31): the merge-answer vertical slice, in order and
  with no slice skipped.**
  - **S1 (A2b2b):** typed merge ask, canonical filing, the legacy fence, and
    `legacy_answer_unverified`.
  - **S2 (A2c):** resolver and compare-and-set claim, with every binding
    rechecked under the row lock.
  - **S3 (A3):** the crew-merge consumer and one receipt per target.
  - **S4 (A4):** every outcome on the question; remove the silent-skip echo.
  - **Toffoli acceptance:** see design.md, A5.
  - **Decided by Sidd (Dec 31):** the grant expires at the earlier of 24
    hours and any existing authority's expiry; the crew may undraft its own
    PRs as a separate receipt; "a yes is the owner's to merge" is superseded
    for typed, scoped asks only.
  - **Red-team amendments (Dot r1 on #834):** server-derived owner and exact
    immutable targets; 24 hours from server acceptance, never past existing
    authority, never creating consent; recheck at both undraft and merge
    dispatch inside `merge_and_tell`; causal evidence before `applied`, with
    `attribution_unknown` otherwise; keep the legacy changes and close
    effects until typed equivalents replace them; A5 ships as a consumer
    under A3, after the close release.
  - **Tests (Dot's list):** a positive case; "I'll merge it"; a yes to the
    wrong kind; an old or short SHA; a swapped project or repo with the same
    PR number; an expired or revoked grant; a stale-worker race; a duplicate
    dispatch; a cross-tenant set; a draft or failing check; a head shift while
    pending; a partial set; a manual merge or an uncertain timeout; an
    unavailable receipt store; and no false applied in the UI. Also:
    revocation, expiry or an authority change after the claim, while CI runs
    and right before dispatch (own drafts only); a verified SHA after a
    timeout; real changes-requested repair and an explicit close still
    working; and historical applied effects staying immutable.
- [ ] Validate actual scoped owner answer -> one effect/receipt and unchanged
  unrelated sprint throughput, real owner cap and no new model calls; Muse gate.

## Acceptance cases

- `yes`, `Yes, release planning`, `release it` enable only exact close release;
  `release only if tests pass`, `yes after CI`, `yes but ask first`, `no`, unknown
  prose and spoofed crew/foreign/closed/stale answers do not. Verified/drained
  release stays independent. No other permission changes.
- Two tabs/reconnect/retry, differing idempotency token same command: one accepted
  revision and same receipt; conflicting token/answer, withdrawn or wrong scope
  refuse; late override does not inherit previous effect/protection.
- Owner follow-up x2 (final turn explicit answer/reply), third refused; crew clarification x1, second refused;
  concurrent cap attempts at most two, replay no quota; owner reply to clarification
  counts; one linked fresh question after cap only if still blocked; no loops.
- Answer accepted but not consumed, failed/silent worker, uncertain effect, stale
  or unreadable receipt: waiting/unverified; no implied paid/merge/release.
- Successful local effect + durable receipt atomically, rollback if receipt write
  fails; crash after external effect reconciles exact identity without duplicate;
  duplicate consumer/sweeps return existing effect. Real failure with typed reason
  could-not-apply; historical answer revision never reinterpreted as current.
- Verified prior receipt or drained fallback planning never gets owner-release
  credit; actual scoped next plan created by owner release records one exact link.
- Same display name, other tenant/generation/project, stale question/repo/head,
  revoked authorization, preview mode, and spoofed IDs/URLs cannot read/write
  receipts or apply actions. No additional email, model spend, settings or caps.
- Decisions and room show the same typed source, links and time, including
  historical revisions; pending/could-not-apply shown honestly. No display until
  consumer-proof path verified.
