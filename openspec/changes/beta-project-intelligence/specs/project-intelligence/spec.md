# Project intelligence

## ADDED Requirements

### Requirement: Facts are pinned, immutable and classified
Beta SHALL store each finding as an immutable fact tied to one baseline, one revision and one
source locator, classified as observed, inferred, recommendation, contested or unknown.

#### Scenario: Misleading README
- **WHEN** the README claims a deployment that no evidence supports
- **THEN** the fact is stored as inferred or unknown, never observed

#### Scenario: Repository changes mid-analysis
- **WHEN** a commit lands on the default branch while Beta runs
- **THEN** every fact in the baseline cites the one pinned SHA

### Requirement: Maturity scores come from evidence
Each dimension's score SHALL be assigned by a versioned deterministic rule from fact IDs, and
`unknown`, `n/a` and `0 absent` SHALL be distinct.

#### Scenario: Unreadable checks
- **WHEN** check runs cannot be read for lack of permission
- **THEN** the test-evidence dimension is `unknown`, not 0

#### Scenario: CLI project
- **WHEN** the project is a CLI with no web endpoint
- **THEN** the runtime-health dimension is `n/a` with that reason

### Requirement: Every role reads the same baseline
Planning, chat, meetings, engineer, QA, DevOps and the HQ page SHALL read project facts
through one scoped query that names the baseline it answered from.

#### Scenario: Same question to several roles
- **WHEN** the PO, Principal Engineer and DevOps are each asked how CI is set up
- **THEN** each answer cites facts from the same baseline ID that HQ shows

#### Scenario: Cross-tenant ID
- **WHEN** a query supplies a fact ID that belongs to another tenant
- **THEN** nothing is returned

### Requirement: Fresh verified intelligence wins over an old published dossier
Crew facts SHALL come from the newest verified baseline, while the published dossier stays the
owner's narrative.

#### Scenario: Older settled dossier
- **WHEN** a merged dossier exists and a newer baseline is verified
- **THEN** the crew reads the newer baseline, and HQ shows both with their dates

#### Scenario: Declined publication
- **WHEN** the owner declines the dossier PR
- **THEN** the verified facts remain usable internally; a rejected verification never does
