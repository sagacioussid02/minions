## ADDED Requirements

### Requirement: Consent files the notifier test

When the owner grants autonomy consent on a project whose current notifier route is not PROVEN, the same write SHALL set `notifier_test_requested_at`. Nothing SHALL backfill or infer a request for an existing project.

#### Scenario: Consent on an unproven project
- **WHEN** the owner grants consent on a project whose route is UNPROVEN or UNKNOWN
- **THEN** a test request is filed in the same write, and the next review job sends it as today

#### Scenario: Consent on a proven project
- **WHEN** the owner grants consent on a project whose route is PROVEN at the current generation
- **THEN** no new test is requested

#### Scenario: An existing project with consent and no proof
- **WHEN** a project already has consent and no proof, as the five founder projects do
- **THEN** nothing is filed for it until the owner re-confirms consent or presses send-test

### Requirement: The notifier route is the unit of proof

A route SHALL be keyed by tenant, immutable project id, channel, recipient and config generation, never by display name. Its state SHALL be UNPROVEN, PROVEN, DEGRADED or UNKNOWN, and UNKNOWN SHALL refuse. A channel or recipient change SHALL bump the generation and return the route to UNPROVEN.

#### Scenario: The same project name in another tenant
- **WHEN** two tenants each have a project named `twin`
- **THEN** a proof or failure on one never changes the other's route

#### Scenario: The recipient changes mid-test
- **WHEN** the recipient changes while a test is in flight
- **THEN** the generation bumps, and the older test's result cannot prove the new route

### Requirement: Observations are labelled, authenticated and ordered

`run_test` SHALL record `provider_accepted`, not "delivered", and in Phase 1 a `provider_accepted` observation at the current generation SHALL make the route PROVEN. A click on the test notification's one-time challenge link SHALL record `owner_confirmed`. The token SHALL be single-use, short-lived and bound to the route and the owner. Each observation SHALL carry a per-route sequence number. An older success SHALL NOT clear a newer failure. Self-heal SHALL require a success on the same route at the current generation.

#### Scenario: Provider acceptance proves the route
- **WHEN** the mail server accepts the test notification at the current generation
- **THEN** the route is PROVEN, the record says provider acceptance and never "delivered", and a later click on the challenge link adds owner_confirmed to the same route

#### Scenario: An old success after a new failure
- **WHEN** a success with a lower sequence number is recorded after a failure
- **THEN** the route stays DEGRADED

#### Scenario: An expired or reused challenge
- **WHEN** a challenge link is clicked after it expires, or a second time
- **THEN** nothing is recorded as owner_confirmed

#### Scenario: A delivery on another project
- **WHEN** a notice for another project, or on another channel, is delivered
- **THEN** this route is not healed

### Requirement: One Needs-You item and gate 11 read the route

An unproven route with consent SHALL show exactly one Needs-You item per project per config generation, with send-test inline, deduplicated retries and no extra reminder emails (the test notification itself is still sent). The item SHALL close only on a proof at the current generation. Gate 11 SHALL read the route state, and every other merge gate SHALL still apply.

#### Scenario: A founder project after one owner action
- **WHEN** the owner re-confirms consent or presses send-test and the test is observed
- **THEN** the item closes and gate 11 passes, and the next low-risk, exact-head-reviewed, CI-green crew PR still clears every other gate

#### Scenario: Two workers claim the same test
- **WHEN** two workers claim the same route and request generation
- **THEN** only the winning claim sends, the duplicate claimant sends nothing, and the winner's valid proof stands

#### Scenario: Consent revoked
- **WHEN** consent is revoked while a test request is pending or after the route is PROVEN
- **THEN** the pending automatic request is not sent and merge dispatch is blocked, independently of the proof, and an existing valid proof is not deleted
- **AND** an explicit owner send-test stays available as its own authorized test, where current policy allows it, and never counts as merge consent

#### Scenario: A new result cannot be persisted
- **WHEN** a new test result cannot be persisted, or the effective route state is stale or unknown
- **THEN** that result neither creates nor advances a proof, and the gate fails closed on the unknown state

#### Scenario: Personas #124
- **WHEN** the notifier is proven on twin/personas
- **THEN** #124 counts as delivered only when /health returns 200 at the deployed SHA; the notifier is one blocker there, not assumed to be the only one

### Requirement: Attempts are causal, and the cutover has one source of truth

A test attempt SHALL be assigned its per-route sequence durably before it is sent, with claims deduplicated per route and request generation and completion by a monotonic compare-and-set that rejects a stale claim or generation. A challenge SHALL bind the notice id, sequence, current owner and session, recipient and generation, SHALL require an explicit authenticated action (not a GET), and SHALL be consumed atomically once. A change of owner or recipient authority, provider or credential, route config, or project id SHALL invalidate exactly the dependent routes. Consent and the route's test request SHALL be written in one transaction on canonical project id and consent generation, failing closed on a partial or unreadable write. A display-name write or an ignored persistence failure SHALL NOT count as proof. Every reader of gate 11 SHALL read the same route snapshot with no permissive fallback to legacy flags, and a legacy timestamp not bound to a route SHALL NOT prove a route. Revoking consent SHALL stop merge and send claims without deleting a valid proof.

#### Scenario: An old challenge or old failure after a newer attempt
- **WHEN** an older notice's challenge is clicked, or an older failure lands, after a newer attempt on the same route
- **THEN** neither changes the route state set by the newer attempt

#### Scenario: A mail scanner fetches the challenge link
- **WHEN** the challenge link is fetched without the authenticated owner action
- **THEN** nothing is recorded as owner_confirmed and the challenge stays unconsumed

#### Scenario: Owner replaced, or same name in the same tenant
- **WHEN** the project owner is replaced, or two projects in one tenant share a name with different ids
- **THEN** the old owner's challenge cannot confirm, and a proof on one project id never applies to the other

#### Scenario: Persistence fails or scope is missing at the gate
- **WHEN** the proof write returns False, the consent row is missing or unreadable, or consent is revoked while gate 11 is evaluated
- **THEN** gate 11 refuses, and a legitimate earlier proof stays intact

#### Scenario: Legacy flag only
- **WHEN** a project has a legacy notifier_verified_at but no route record
- **THEN** gate 11 treats the route as UNPROVEN until the per-route cutover re-tests it
