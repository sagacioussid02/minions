# HQ counts: one source of truth (C2)

## Why

The HQ console contradicts itself on counts — not spend (that is A1,
`hq-spend-fence`), but the plain integers an owner reads to know whether
the crew is working:

- Open PRs have shown **6 and 21 on the same build** with zero PR activity
  in between, and "merged today" figures have appeared in runs where
  GitHub records no merges at all.
- The sidebar headline counter and the PR list have published different
  numbers under the same "Open PRs" label (Dec 30 RCA, item 2: the
  counter counts sync-confirmed PRs only; the list lists every row).
- Sentry has shown "5 sites up" beside "No sites added yet" on the same
  page (Dec 30 RCA, item 3: one label, two inventories — probe samples
  vs deployment-discovered monitoring targets).
- Crew numbers have appeared as at least four different figures on
  surfaces viewed the same day — a 5-minute activity count, a 30-day
  synthesized seat count ("51 of 70"), a person-folded count, and a
  profile-registry count (Dec 30 RCA, item 4; issue #791) — all labelled
  as the crew.
- NEEDS YOU showed 35 while its own strip displayed parts summing to 41
  (Dec 30 RCA, item 5). The 35 is correct by its definition — pending
  approvals plus waiting questions, with merge requests counted as a
  separate published figure — but nothing on the surface says so, so a
  correct count reads as a bug.
- The Decisions page has shown no questions section at all while every
  server-rendered surface showed 33 waiting (Dec 30 RCA, item 6: the
  count is server-side, the list is a client-only fetch that renders
  nothing while loading and fails whole on one malformed row). The
  tempting repair — exclude the malformed row from the count — is its
  own defect: a genuinely waiting item whose display label is malformed
  is still waiting, and dropping it redefines eligibility to fix a
  rendering bug.
- The Decisions surface has also shown a dossier-only state — "1
  dossier approval" above a global "Nothing waiting on you from the
  crew" (Dot's Jan 1 UX pass, recorded on #831) — where the approval is
  a real pending record but is not evidence of an open PR, and the
  empty-state copy claims a scope it does not have.

In every verified case the underlying stores were consistent. Each
individual number was defensible; the defect is that two surfaces publish
different definitions under one label, from different code paths, at
different snapshots, with no identity attached that would let anyone
prove the two readings were even taken from the same state. The Dec 29
one-source-of-truth program already fixed this pattern where it was
applied (one cost snapshot, one waiting-questions definition, one PR
list). The counts that never got that treatment are the ones still
flipping. This change gives them the same discipline A1 gives spend
figures, generalized to every published count.

## What changes

- **Inventory first:** every count on every HQ surface, with the code
  path that produces it today. The Dec 30 on-surface RCA and the Dec 29
  inconsistency inventory are the starting draft; each entry is
  re-verified against current main before it is relied on.
- **A definitional registry:** every published count gets one entry —
  a stable count id, one definition in one sentence, the authoritative
  store and the single query or function that computes it, its unit, its
  window, its scope, its owner surface, and the only label(s) it may be
  published under. Two definitions may coexist only under distinct
  labels. Correct-by-design counts that look inconsistent are recorded
  as such, with the reason.
- **A canonical counts read model:** each registry count is computed
  by exactly one code path against its authoritative store. Surfaces
  read the canonical value; they do not re-derive it. Derived or
  materialized copies (including Replay's as-of approximations) are
  labelled as derived and carry the snapshot they were taken from.
- **Snapshot identity on every count response:** every response that
  carries counts carries two distinct identities, never conflated: the
  **source snapshot identity** of the read that produced them — the
  canonical tenant, project and repo scope, the source snapshot —
  the count's change watermark: a concrete generation or change
  marker over every input class that can change a count's
  membership, never a read time or request timestamp, so a
  repo-binding or decision change with no PR event moves it, two
  readings of unchanged inputs carry the same identity however far
  apart they were taken, an input class it cannot cover marks the
  comparison unverifiable rather than same-state, and a count whose
  store can supply no trustworthy watermark is registered not
  comparable across requests, its disputes unverifiable by rule —
  the explicit window or cutoff, and the
  registry version — and an **output digest** over the canonical vector
  actually computed, beside the request id, the deployment and the
  commit. The source identity names the evidence read; the digest names
  the answer computed from it. Two surfaces can then be compared
  mechanically, per count over the counts they share: readings taken
  from equivalent input evidence that differ on a shared count's
  value or membership are a defect by construction, not two states
  (whole-vector digests compare only over identical count sets and
  scopes; differing subsets are not a disagreement) — and the canonical read retains the evidence behind the
  number (the stable identities of the items counted, and a membership
  digest) so the count can be independently reconstructed, not merely
  re-asserted.
- **A serve-time consistency fence for counts:** a counts response is
  assembled from the canonical read model in one snapshot, and the
  fence verifies the **final serialized payload** — the exact bytes,
  with their provenance — against the canonical snapshot, not merely a
  helper's return value: serializer, cache, proxy or body drift
  downstream of the helper is exactly the failure A1 exists for. On a
  verified local disagreement the canonical value is substituted, the
  corrected payload is re-serialized and re-verified over its exact
  final bytes before serving, the
  disagreement is recorded in a fence log line, and the response is
  marked degraded. If the final payload cannot be verified — mismatch
  or unreadable verification — the affected count is served as
  unavailable, never as an unverified numeric substitute. If the
  canonical read itself fails, the count is likewise unavailable: never
  a retained stale payload presented as current, and never a fabricated
  zero.
- **An evidence protocol for flip claims:** a claim that some layer
  invented a count is settled only by four bound artifacts — the raw
  response, the rendered surface as displayed, the correlated serve
  receipt, and the same-snapshot canonical identifiers (tenant, repo or
  scope, time). The receipt binds the exact final body hash: equal
  hashes show the capture and the receipt describe the same bytes,
  while a capture independently correlated to the receipt's exact
  request — by request id, deployment, path and capture boundary —
  whose hash differs is itself the evidence of a proven divergence,
  not grounds to discard it; evidence that can be bound neither way,
  or whose correlation is not independently established, is
  unverifiable, not a culprit.
  Until the four isolate a layer, no layer is blamed. This is Dot's
  acceptance rule for C2, and A1's capture discipline applied to
  counts.
- **Pinned inclusion, identity and windows:** each registry entry
  pins not just a label but the authoritative inclusion rule behind the
  count — for PR counts, identity is the normalized repo-plus-number,
  confirmation rests on evidence whose freshness is itself stated (no
  access reads as unconfirmed, never as absence), and a merged count
  rests on the actual merge timestamp, never a sync or event
  timestamp; a zero is published only when the repo set and time window
  behind it are complete and verified. Distinctions earlier fixes
  already landed — confirmed vs listed, the merge-request states, the
  Sentry inventories, the jobs and event scopes — are preserved as
  registered distinctions, not flattened in the name of consistency.

## Not in scope

- Spend figures, caps and the cost ledger. A1 (`hq-spend-fence`) owns
  those; C2 consumes A1's serve receipt for correlation and does not
  restate it.
- Changing any count's **definition** to make numbers prettier, larger,
  smaller or easier to reconcile. A definition change is a separate
  change with the owner's approval, recorded against the registry — it
  is never smuggled in as a consistency fix. (If the owner later wants
  NEEDS YOU to include merge requests, that is a definition change,
  not a C2 repair.)
- Any runtime code in this PR, any migration, and any new secret. A
  durable counts store, if one is ever proposed, needs Sidd's yes on
  its migration number, exactly as in A1.
- Any claim that the count flips are cured before repeat live watches
  pass with the evidence protocol satisfied.
