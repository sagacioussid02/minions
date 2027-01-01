## ADDED Requirements

### Requirement: Spend captures keep their raw evidence

A watch capture of a spend surface SHALL store the raw response bytes with their sha256, the response headers (including `x-vercel-id`, `x-vercel-cache`, `age`, `date`, `etag`), the fetched URL and the fetch tool. A capture without raw bytes SHALL be labelled a transcription and SHALL NOT settle a root cause alone. Raw captures SHALL be private with bounded retention, with credentials, cookies and URL secrets redacted, only allowlisted headers kept, and no body or identifier in the public repository.

#### Scenario: An agent-retold figure
- **WHEN** a watch reports spend figures without the raw body
- **THEN** the finding is labelled a transcription and is not used as proof of what the server sent

### Requirement: The server records what it sent

`/api/cost` SHALL log one structured serve receipt per response, keyed by the platform request id, with deployment id, commit, tenant fingerprint, sha256 of the exact body, the aggregate digest, `source_at` and raw and effective counts, and no raw ids or tokens. A receipt for an error response (for example a tenant-resolution or ledger-read failure) SHALL record null for any field that is unavailable, never an invented value, and SHALL still record the sha256 of the exact error body.

A comparison SHALL report match when captured bytes equal a trusted receipt, diverged only when exact deployment, request identity and capture boundaries are established, and unverified when no receipt is found. A missing receipt SHALL NOT be reported as proof the body was not served by this deployment.

#### Scenario: A matching receipt
- **WHEN** a capture's body digest equals the receipt for the same deployment and request id
- **THEN** the comparison reports match

#### Scenario: Missing or incomplete logs
- **WHEN** no receipt exists because retention lapsed, the log write failed, the build is uninstrumented or logs are unreachable
- **THEN** the comparison reports unverified, not "not ours"

#### Scenario: An error response
- **WHEN** the route fails tenant resolution or the ledger read and returns an error body
- **THEN** the receipt records null for the unavailable tenant fingerprint, aggregate digest, `source_at` and counts, and records the sha256 of the exact error body

#### Scenario: A proven divergence
- **WHEN** the deployment, request identity and capture boundaries are established and the digests differ
- **THEN** the comparison reports diverged, without asserting where the change happened

### Requirement: The route fences its figures against the ledger before serving

Before serving any successful numeric spend or cap response, including all-zero, signed or negative figures, the route SHALL compare each outgoing identity's amount, count and cap (including no-project and other-project, shared names, signed corrections and non-sandbox rows, with no-run kept separate) against a separately grouped effective-ledger result from the same tenant, snapshot and as-of. When the tenant has spend-bearing activity (runs, holds or similar evidence) but no cost rows, the route SHALL show an explicit spend-data-missing state, even when the outgoing zeros equal the empty grouped result. This rule applies only to an empty effective ledger with spend-bearing activity: zero or signed-net-zero figures backed by effective cost rows that the fence matches SHALL be served. On mismatch or read failure, the affected cost surface SHALL show unavailable, never a fabricated zero or an unverified stale figure, and unrelated features SHALL keep working. No secondary database write or admission change SHALL be made.

#### Scenario: A correct vector with permuted figures
- **WHEN** the response would carry a correct evidence vector but permuted or wrong sandbox figures at unchanged totals and counts
- **THEN** the route serves unavailable for that surface, not the figures

#### Scenario: A wrong all-zero response
- **WHEN** the response would carry all-zero project figures while the ledger's grouped buckets are non-zero
- **THEN** the route serves unavailable for that surface

#### Scenario: A genuinely inactive tenant
- **WHEN** the tenant has no projects with runs, holds or other spend-bearing activity and its effective ledger is empty
- **THEN** the route serves the zero figures

#### Scenario: Activity with no cost rows
- **WHEN** the tenant has runs, holds or other spend-bearing activity but its effective ledger has no cost rows, even if the outgoing figures are all zero and equal the empty grouped result
- **THEN** the route serves an explicit spend-data-missing state, never zero figures

#### Scenario: Ledger-backed zeros for an active tenant
- **WHEN** the tenant has spend-bearing activity and effective cost rows whose grouped result is zero or signed net zero, and the outgoing figures match it per identity
- **THEN** the route serves those zero figures, not spend-data-missing

#### Scenario: Another tenant's figures
- **WHEN** the outgoing figures come from a different tenant's grouping
- **THEN** the fence refuses and the surface shows unavailable

### Requirement: The response carries verifiable evidence

The response SHALL carry, from the same SQL snapshot as its figures, the canonical per-bucket vector keyed by identity (not position), explicit no-project and other-project buckets, raw and effective counts, and a versioned aggregate digest. The digest SHALL use canonical numeric encoding, sorted identity and tenant and period binding, with an immutable row watermark and manifest revision where available. A read-only verifier SHALL report match only when a comparable original snapshot is established and the observed rendered or captured spend and cap figures, the attached evidence vector and digest, and the reconstructed ledger all agree per identity; mismatch (naming buckets); stale only when a comparable original snapshot is established, the observed figures and evidence agree with that reconstructed original snapshot per identity, and the only difference from the current ledger is a causally identified, non-backdated append; or unverifiable otherwise, including any backdated insert, and SHALL NOT report match or mismatch from a matching count and timestamp alone. Mismatch SHALL require an established comparable original snapshot, otherwise the result is unverifiable; an append not causally identified SHALL be unverifiable. A per-identity disagreement with the reconstructed original snapshot SHALL be reported as mismatch and SHALL take precedence over a later causally identified, non-backdated append; an unidentified or backdated append SHALL keep the result unverifiable, because the original set cannot then be rebuilt with confidence. On disagreement or read failure the surface SHALL show unavailable, never an invented zero.

#### Scenario: The captured swapped split
- **WHEN** a body has correct totals, row count and provenance but the Dec 31 per-project split, and a comparable original snapshot is established
- **THEN** the verifier reports mismatch and names hello, ts, go and no-project
- **AND** without an established comparable snapshot it reports unverifiable

#### Scenario: Same totals, labels permuted
- **WHEN** two buckets' labels are swapped with totals unchanged
- **THEN** the digest differs and the verifier reports mismatch

#### Scenario: A causally identified append
- **WHEN** a comparable original snapshot is established, the observed figures and the attached evidence vector and digest agree with it per identity, and the only ledger difference since the serve is a row with a causal identity later than the serve, not backdated
- **THEN** the verifier reports stale with the added rows, not mismatch

#### Scenario: Correct figures beside wrong evidence, then an append
- **WHEN** a comparable original snapshot is established, the observed figures agree with it but the attached evidence vector or digest does not, and a causally identified, non-backdated row is later appended
- **THEN** the verifier reports mismatch, not stale

#### Scenario: Already-wrong figures followed by an append
- **WHEN** a comparable original snapshot is established, the observed figures disagree with it per identity, and a causally identified, non-backdated row is later appended
- **THEN** the verifier reports mismatch naming the buckets, not stale

#### Scenario: Already-wrong figures followed by an unidentified or backdated append
- **WHEN** the observed figures disagree with what the ledger shows, and a row whose causal order cannot be established, or a backdated row, is added between the serve and the verify
- **THEN** the verifier reports unverifiable, not mismatch, because the original set cannot be rebuilt with confidence

#### Scenario: An append that is not causally identified
- **WHEN** a row is added between the serve and the verify and its causal order relative to the serve cannot be established
- **THEN** the verifier reports unverifiable

#### Scenario: A backdated append or a changed budget
- **WHEN** a backdated row is inserted (whether or not the count changes), or a row or the budget manifest changes at an unchanged count
- **THEN** the verifier reports unverifiable, not match or mismatch

#### Scenario: Signed corrections and superseded estimates
- **WHEN** the ledger holds a signed correction and a superseded estimate
- **THEN** the vector and digest count the effective entries only, and verification matches

### Requirement: Attestation and surface closure need Sidd's yes

A body signature SHALL be detached over the digest of the exact canonical payload excluding the signature, with a versioned key id and algorithm checked against a trusted verifier key registry, binding tenant scope, request, deployment, commit, source time and response digest. A corrupted or invalid signature under a known active key, post-sign mutation, or wrong tenant or deployment identity SHALL be an integrity failure; an authentic older signed response presented for another request or outside freshness SHALL be stale and rejected; both SHALL refuse any current positive claim; an unknown key, missing key or legacy response SHALL be unverified, never proof of "not ours". No private signing key SHALL be in a browser, client or log, and the key and its rotation need Sidd's yes. Hosting and DNS settings changes SHALL be recommendations only until Sidd approves each.

#### Scenario: A mutated signed body
- **WHEN** a signed body is changed after signing, or its signature is invalid under a known active key
- **THEN** the verifier reports an integrity failure

#### Scenario: A replayed old body
- **WHEN** a valid signed body from an earlier request is presented again
- **THEN** the verifier reports stale and rejects it, distinct from an integrity failure

#### Scenario: A legacy unsigned body
- **WHEN** a body from before cutover carries no signature or an unknown key
- **THEN** the verifier reports unverified, not "not ours"
