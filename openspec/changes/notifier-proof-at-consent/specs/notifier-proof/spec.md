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

An unproven route with consent SHALL show exactly one Needs-You item per project per config generation, with send-test inline, deduplicated retries and no emails. The item SHALL close only on a proof at the current generation. Gate 11 SHALL read the route state, and every other merge gate SHALL still apply.

#### Scenario: A founder project after one owner action
- **WHEN** the owner re-confirms consent or presses send-test and the test is observed
- **THEN** the item closes and gate 11 passes, and the next low-risk, exact-head-reviewed, CI-green crew PR still clears every other gate

#### Scenario: Refusals
- **WHEN** consent is revoked at the same moment, two workers send the same test, or the result cannot be persisted
- **THEN** the route is not PROVEN and the gate refuses

#### Scenario: Personas #124
- **WHEN** the notifier is proven on twin/personas
- **THEN** #124 counts as delivered only when /health returns 200 at the deployed SHA; the notifier is one blocker there, not assumed to be the only one
