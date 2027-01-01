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
- No branch on origin renders a "$100.00" budget figure under `web/`. So
  neither a preview of any branch nor an old production deployment explains
  the "$100" wording, which supports Muse's finding that the body was
  assembled outside this codebase.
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

## F2. Serve receipt (no migration)

`/api/cost` writes one structured log line per response, keyed by the
platform request id. The line holds:
- the deployment id and commit;
- the tenant fingerprint;
- the sha256 of the exact response body;
- the aggregate digest (F3);
- `source_at` and the raw and effective row counts.

It holds no raw ids, tokens or amounts beyond what the body already carries.
A capture's body digest can then be compared with the serving side's record
for the same request id:
- **Our body:** the digests match.
- **Altered in transit or rendering:** the digests differ.
- **Not served by us:** there's no record.

Durable storage in a table is a later step that needs Sidd's yes on its
migration number.

## F3. Ledger-verifiable response

In the same SQL snapshot that produces the figures, the response adds:
- the canonical per-bucket vector, keyed by canonical project identity and
  label, never by array position;
- explicit no-project and other-project buckets, with no-run kept separate
  and never added to project sums;
- raw and effective counts;
- a versioned aggregate digest over the canonical effective-ledger
  identity/value tuples plus the budget manifest identity/value (Dot's Dec 30
  design).

A read-only verifier (`minions cost verify`, dry-run by default) recomputes
the vector and digest from the ledger as of the response's `source_at` and
row count, and reports one of:
- `match`;
- `mismatch`, naming the buckets that differ;
- `stale`: the ledger moved since, with the rows added after.

It compares the vector, never totals alone. A totals-only check passes the
captured swapped split.

This absorbs Dot's serve-time acceptance list (Jan 1 02:56Z): raw versus
effective, superseded estimates, signed corrections, null or empty labels,
shared names, non-sandbox projects, one snapshot, identity not position, and
unavailable on disagreement or read failure with no invented zero.

## F4. Deployment attestation

The server signs the body digest, deployment id, commit, request id and
`source_at` with a server-only key. The verifier checks the signature. A body
assembled anywhere else fails verification, whatever labels it wears. The
key is a new secret, so provisioning it needs Sidd's yes. Until then, F2 and
F3 stand alone.

## F5. Closing second surfaces (recommendations only)

The concrete settings recommendations are on the private thread. Each one is
a hosting or DNS settings change, and each needs Sidd's yes. Nothing in this
spec changes a setting.

## Order

F0 gaps closed (Sidd), then F1, then F2, then F3, then F4 (after the secret
yes), then F5 (after the settings yes). Each later build follows the usual
triangle, and no cure is claimed until repeat live watches pass.
