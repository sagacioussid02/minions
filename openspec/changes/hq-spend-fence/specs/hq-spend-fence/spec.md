## ADDED Requirements

### Requirement: Spend captures keep their raw evidence

A watch capture of a spend surface SHALL store the raw response bytes with their sha256, the response headers (including `x-vercel-id`, `x-vercel-cache`, `age`, `date`, `etag`), the fetched URL and the fetch tool. A capture without raw bytes SHALL be labelled a transcription and SHALL NOT settle a root cause alone. Raw captures SHALL be private with bounded retention, with credentials, cookies and URL secrets redacted, only allowlisted headers kept, and no body or identifier in the public repository.

#### Scenario: An agent-retold figure
- **WHEN** a watch reports spend figures without the raw body
- **THEN** the finding is labelled a transcription and is not used as proof of what the server sent

### Requirement: The server records what it sent

`/api/cost` SHALL log one structured serve receipt per response, keyed by the platform request id, with deployment id, commit, tenant fingerprint, sha256 of the exact body, the aggregate digest, `source_at` and raw and effective counts, and no raw ids or tokens.

A comparison SHALL report match when captured bytes equal a trusted receipt, diverged only when exact deployment, request identity and capture boundaries are established, and unverified when no receipt is found. A missing receipt SHALL NOT be reported as proof the body was not served by this deployment.

#### Scenario: A matching receipt
- **WHEN** a capture's body digest equals the receipt for the same deployment and request id
- **THEN** the comparison reports match

#### Scenario: Missing or incomplete logs
- **WHEN** no receipt exists because retention lapsed, the log write failed, the build is uninstrumented or logs are unreachable
- **THEN** the comparison reports unverified, not "not ours"

#### Scenario: A proven divergence
- **WHEN** the deployment, request identity and capture boundaries are established and the digests differ
- **THEN** the comparison reports diverged, without asserting where the change happened

### Requirement: The route fences its figures against the ledger before serving

Before serializing any positive figure, the route SHALL compare each outgoing identity's amount, count and cap (including no-project and other-project, shared names, signed corrections and non-sandbox rows, with no-run kept separate) against a separately grouped effective-ledger result from the same tenant, snapshot and as-of. On mismatch or read failure, the affected cost surface SHALL show unavailable, never a fabricated zero or an unverified stale figure, and unrelated features SHALL keep working. No secondary database write or admission change SHALL be made.

#### Scenario: A correct vector with permuted figures
- **WHEN** the response would carry a correct evidence vector but permuted or wrong sandbox figures at unchanged totals and counts
- **THEN** the route serves unavailable for that surface, not the figures

#### Scenario: Another tenant's figures
- **WHEN** the outgoing figures come from a different tenant's grouping
- **THEN** the fence refuses and the surface shows unavailable

### Requirement: The response carries verifiable evidence

The response SHALL carry, from the same SQL snapshot as its figures, the canonical per-bucket vector keyed by identity (not position), explicit no-project and other-project buckets, raw and effective counts, and a versioned aggregate digest. The digest SHALL use canonical numeric encoding, sorted identity and tenant and period binding, with an immutable row watermark and manifest revision where available. A read-only verifier SHALL report match, mismatch (naming buckets), stale (a causally identified append) or unverifiable (the exact historical set cannot be rebuilt), and SHALL NOT report match or mismatch from a matching count and timestamp alone. On disagreement or read failure the surface SHALL show unavailable, never an invented zero.

#### Scenario: The captured swapped split
- **WHEN** a body has correct totals, row count and provenance but the Dec 31 per-project split
- **THEN** the verifier reports mismatch and names hello, ts, go and no-project

#### Scenario: Same totals, labels permuted
- **WHEN** two buckets' labels are swapped with totals unchanged
- **THEN** the digest differs and the verifier reports mismatch

#### Scenario: A concurrent ledger append
- **WHEN** a row is added between the serve and the verify
- **THEN** the verifier reports stale with the added rows, not mismatch

#### Scenario: A backdated append or a changed budget at unchanged counts
- **WHEN** a backdated row is inserted, or the budget manifest changes, without changing the row count
- **THEN** the verifier reports unverifiable, not match or mismatch

#### Scenario: Signed corrections and superseded estimates
- **WHEN** the ledger holds a signed correction and a superseded estimate
- **THEN** the vector and digest count the effective entries only, and verification matches

### Requirement: Attestation and surface closure need Sidd's yes

A body signature SHALL be detached over the digest of the exact canonical payload excluding the signature, with a versioned key id and algorithm checked against a trusted verifier key registry, binding tenant scope, request, deployment, commit, source time and response digest. An invalid signature under a known active key, post-sign mutation, wrong deployment or tenant, or replay SHALL be an integrity failure; a replayed old body SHALL be stale; an unknown key, missing key or legacy response SHALL be unverified, never proof of "not ours". No private signing key SHALL be in a browser, client or log, and the key and its rotation need Sidd's yes. Hosting and DNS settings changes SHALL be recommendations only until Sidd approves each.

#### Scenario: A mutated signed body
- **WHEN** a signed body is changed after signing, or its signature is invalid under a known active key
- **THEN** the verifier reports an integrity failure

#### Scenario: A replayed old body
- **WHEN** a valid signed body from an earlier request is presented again
- **THEN** the verifier reports stale

#### Scenario: A legacy unsigned body
- **WHEN** a body from before cutover carries no signature or an unknown key
- **THEN** the verifier reports unverified, not "not ours"
