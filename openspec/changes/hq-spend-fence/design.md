# Design: HQ spend fence

## F0. Inventory

This repository is public, so the full inventory is kept on the team's
private discussion thread, not here. It was taken on Jan 1 at 03:02Z, read
only. The design rests on these points:

- One HQ hosting project serves the production domain. Its production
  deployment at the time of the Dec 31 18:51 MST capture is the one named in
  the captured provenance.
- Older production deployments and per-branch preview deployments stay
  reachable at their own deployment URLs, each running its own commit.
- No branch on origin has a literal "$100.00" budget under `web/`. That can't
  rule out a budget value read dynamically from a manifest. The capture has
  no raw bytes. So the outside-assembler hypothesis stays a hypothesis until
  a raw capture can be compared with a comparable snapshot.
- Runtime logs hold only the function's own console output, so finding no
  runtime log line for the captured request id proves nothing either way.
- Some questions only the owner's hosting and DNS accounts can settle:
  - DNS or proxies outside the hosting team;
  - other accounts serving an HQ build;
  - which database each environment is configured for;
  - firewall rules and rewrites;
  - the platform request log for the captured request id;
  - how the watch fetched the page.

## F1. Capture integrity

A figure that an agent reads and retells is not evidence of what the server
sent. Every watch capture of a spend surface stores:
- the raw response bytes and their sha256;
- the response headers, including `x-vercel-id`, `x-vercel-cache`, `age`,
  `date` and `etag`;
- the URL as fetched, and the fetch tool or browser.

A capture without raw bytes is labelled as a transcription, and it never
settles a root cause alone.

Raw captures are kept private, with bounded retention. Credentials, cookies
and URL secrets are redacted, and only allowlisted response headers are
kept. No captured body or identifier goes into this public repository.

## F2. Serve receipt (no migration)

`/api/cost` writes one structured log line per response, keyed by the
platform request id. The line holds:
- the deployment id and commit;
- the tenant fingerprint;
- the sha256 of the exact response body;
- the aggregate digest (F3);
- `source_at` and the raw and effective row counts.

It holds no raw ids, tokens or amounts beyond what the body already carries.
A receipt for an error response, such as a tenant-resolution or ledger-read
failure, records null for every field that is unavailable and never an
invented value; it still records the sha256 of the exact error body.
A capture's body digest can then be compared with the serving side's record
for the same request id:
- **match:** the captured bytes equal the bytes a trusted receipt records.
- **diverged:** the captured bytes differ from the receipt. This is reported
  only when the exact deployment, request identity and capture boundaries
  are established. It shows divergence, not necessarily tampering in
  transit.
- **unverified:** no receipt was found. Incomplete retention, a failed log
  write, an old or uninstrumented build, or logs that can't be reached all
  land here. A missing receipt is never proof that the body wasn't ours.

Durable storage in a table is a later step that needs Sidd's yes on its
migration number.

## F3. Serve-time fence and ledger-verifiable response

**The serve-time fence (this is Sidd's invariant).** Before the route
serves any successful numeric spend or cap response, it checks the outgoing `sandbox_limits` and
totals against a separately grouped effective-ledger result. Both come from
the same tenant, the same snapshot and the same as-of. This covers every
response, including ones that are all zeros, signed or negative, because a
wrong $0 is the reported defect and a zero-only payload must not bypass the
fence. The check:
- compares each identity's amount, count and cap;
- covers no-project and other-project buckets, duplicate or shared names,
  signed corrections and non-sandbox rows;
- keeps no-run orthogonal.

When the tenant has spend-bearing activity, such as runs or holds, but no
cost rows, the route shows an explicit spend-data-missing state. It does this
even when the outgoing zeros equal the empty grouped result, because that is
#772's fail-loud case (with #780), not a genuinely inactive tenant. Only a
tenant with no spend-bearing activity may show zeros from an empty ledger.
This rule is about an empty effective ledger only: zero or signed-net-zero
figures backed by effective cost rows, which the fence matches per identity,
are served as zeros.

On a mismatch or a read failure, the affected cost surface shows a truthful
unavailable state: no fabricated zero and no unverified stale figure.
Unrelated features keep working. There are no secondary database writes and
no change to admission. A wrong body can't pass by carrying a correct
evidence vector.

**The evidence the response carries.** In the same SQL snapshot, the response
adds:
- the canonical per-bucket vector, keyed by canonical project identity and
  label, never by array position;
- explicit no-project and other-project buckets, with no-run kept separate
  and never added to project sums;
- raw and effective counts;
- a versioned aggregate digest over the canonical effective-ledger
  identity/value tuples plus the budget manifest identity/value (Dot's Dec 30
  design).

The digest uses canonical numeric encoding, sorted identities, and a tenant
and period binding. Where available, it also carries an immutable row
watermark and the manifest revision.

A read-only verifier (`minions cost verify`, dry-run by default) recomputes
the vector and digest and reports one of:
- `match`: only when a comparable original snapshot is established, and the
  observed rendered or captured spend and cap figures, the attached evidence
  vector and digest, and the reconstructed ledger all agree per identity. A
  correct vector beside permuted `sandbox_limits` is `mismatch`.
- `mismatch`, naming the buckets that differ;
- `stale`: only when a comparable original snapshot is established, the
  observed figures and evidence agree with that reconstructed original
  snapshot per identity, and the only difference from the current ledger is
  an append that is causally identified and not backdated, with the added rows
  named. This is the one stale branch. Figures or evidence that already
  disagreed with the original snapshot are `mismatch`, and that takes
  precedence over a later causally identified, non-backdated append. An
  unidentified or backdated append still makes the result `unverifiable`.
- `unverifiable`: the exact historical set can't be rebuilt. This covers any
  append that isn't causally identified, every backdated insert (whether or
  not it changes the count), and a changed estimate, correction, row or budget
  manifest at an unchanged count.

A `mismatch` needs an established comparable original snapshot. Without one,
even the captured swapped split is `unverifiable`.

`source_at` and a row count are not a time machine. A matching count and
timestamp never yield `match` or `mismatch` alone.

It compares the vector, never totals alone. A totals-only check passes the
captured swapped split.

This absorbs Dot's serve-time acceptance list (Jan 1 02:56Z): raw versus
effective, superseded estimates, signed corrections, null or empty labels,
shared names, non-sandbox projects, one snapshot, identity not position, and
unavailable on disagreement or read failure with no invented zero.

## F4. Deployment attestation (detached)

The signature is detached: in a header or sidecar, over the digest of the
exact canonical payload, excluding the signature itself. It carries a
versioned key id and algorithm, and it binds:
- the canonical tenant scope;
- the request id;
- the deployment, commit and source time;
- the response digest.

The verifier checks it against a trusted verifier-key registry:
- **valid:** signed by a known active key, and fresh.
- **integrity failure:** a corrupted or invalid signature under a known active
  key, a change after signing, or the wrong tenant or deployment identity.
- **stale (rejected):** an authentic, validly signed older response presented
  for a different request or outside the freshness window.

Both refuse any current positive claim, and the two states never overlap.
- **unverified:** an unknown key, no key available, or a legacy or
  uninstrumented response. This lasts until cutover, and it is never proof
  that the body is "not ours".

No private signing key is ever in a browser, a client or a log. The key, its
rotation and any related settings each need Sidd's yes. Until then, F2 and
F3 stand alone.

F0's external gaps may stay open while read-only capture and diagnostics go
ahead. No one claims the domain is closed before the inventory, the
approvals and an observed verification are all done.

## F5. Closing second surfaces (recommendations only)

The concrete settings recommendations are on the private thread. Each one is
a hosting or DNS settings change, and each needs Sidd's yes. Nothing in this
spec changes a setting.

## Order

- **F0:** the inventory is under way, and its external gaps stay listed as
  open.
- **F1, and separately approved bounded F2 and F3:** these can proceed while
  the gaps are open, without claiming the domain is closed.
- **F4:** only after Sidd's yes on the secret.
- **F5:** only after Sidd's yes on the settings.

Each later build follows the usual triangle, and no cure is claimed until
repeat live watches pass.
