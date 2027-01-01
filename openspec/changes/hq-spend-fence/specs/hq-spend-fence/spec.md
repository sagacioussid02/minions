## ADDED Requirements

### Requirement: Spend captures keep their raw evidence

A watch capture of a spend surface SHALL store the raw response bytes with their sha256, the response headers (including `x-vercel-id`, `x-vercel-cache`, `age`, `date`, `etag`), the fetched URL and the fetch tool. A capture without raw bytes SHALL be labelled a transcription and SHALL NOT settle a root cause alone.

#### Scenario: An agent-retold figure
- **WHEN** a watch reports spend figures without the raw body
- **THEN** the finding is labelled a transcription and is not used as proof of what the server sent

### Requirement: The server records what it sent

`/api/cost` SHALL log one structured serve receipt per response, keyed by the platform request id, with deployment id, commit, tenant fingerprint, sha256 of the exact body, the aggregate digest, `source_at` and raw and effective counts, and no raw ids or tokens.

#### Scenario: A capture compared with the serve receipt
- **WHEN** a capture's body digest is compared with the receipt for its request id
- **THEN** a match shows our body, a difference shows alteration after serving, and no receipt shows the body was not served by this deployment

### Requirement: The response proves its own figures against the ledger

The response SHALL carry, from the same SQL snapshot as its figures, the canonical per-bucket vector keyed by identity (not position), explicit no-project and other-project buckets, raw and effective counts, and a versioned aggregate digest. A read-only verifier SHALL recompute the vector and digest from the ledger as of the response's `source_at` and row count and report match, mismatch (naming buckets) or stale. On disagreement or read failure the surface SHALL show unavailable, never an invented zero.

#### Scenario: The captured swapped split
- **WHEN** a body has correct totals, row count and provenance but the Dec 31 per-project split
- **THEN** the verifier reports mismatch and names hello, ts, go and no-project

#### Scenario: Same totals, labels permuted
- **WHEN** two buckets' labels are swapped with totals unchanged
- **THEN** the digest differs and the verifier reports mismatch

#### Scenario: A concurrent ledger append
- **WHEN** a row is added between the serve and the verify
- **THEN** the verifier reports stale with the added rows, not mismatch

#### Scenario: Signed corrections and superseded estimates
- **WHEN** the ledger holds a signed correction and a superseded estimate
- **THEN** the vector and digest count the effective entries only, and verification matches

### Requirement: Attestation and surface closure need Sidd's yes

A body signature SHALL use a server-only key whose provisioning needs Sidd's yes, and a body that fails verification SHALL be reported as not ours. Hosting and DNS settings changes SHALL be recommendations only until Sidd approves each.

#### Scenario: A body assembled elsewhere
- **WHEN** a body carries production's labels but no valid signature
- **THEN** the verifier reports it as not produced by this deployment
