## ADDED Requirements

### Requirement: One table per domain is the single source

Each policy domain SHALL be defined by exactly one decision table, kept as a versioned data file in the repository. A generator SHALL produce exactly one Python module and one TypeScript module from each table, and no hand-written copy of a domain's rule SHALL decide anything once that domain is flipped. A generated module SHALL carry its table version and the table's content hash, and CI SHALL fail when a generated module differs from a fresh generation of its table.

#### Scenario: A rule edited in one runtime only
- **WHEN** a change edits the generated Python module or the generated TypeScript module without editing the table
- **THEN** CI regenerates from the table, the diff fails the build, and neither edit can merge

#### Scenario: A rule change done properly
- **WHEN** a table's rows change and its table version is bumped
- **THEN** both generated modules change in the same pull request, carry the new version, and are reviewed as one rule change through the normal gate

### Requirement: The pure-function contract

A generated module SHALL be a pure function of its facts: it SHALL perform no I/O, read no clock, environment or randomness, and SHALL return the same verdict for the same facts in both runtimes. Time SHALL be supplied as a fact by the caller. Every verdict SHALL carry the table version and a list of machine-readable reason codes, for allows as well as refusals.

#### Scenario: The grant-cap decision
- **WHEN** a caller asks whether a merge grant issued 25 hours ago is still valid
- **THEN** the caller passes the issue time and the current time as facts, and the verdict refuses with the grant-expiry reason, identically in Python and TypeScript

#### Scenario: Same facts, both runtimes
- **WHEN** the same fact set is decided by the Python module and by the TypeScript module
- **THEN** the verdict and the reason codes are identical

### Requirement: Missing or malformed facts fail closed

A required fact that is missing, null where the domain's fact schema forbids it, or of the wrong type SHALL yield the domain's refuse verdict with a reason naming the fact (`fact_missing:<name>` or `fact_malformed:<name>`). No domain's default row SHALL allow: a fact combination matched by no other row SHALL fall to the explicit default row, which SHALL refuse. A table without an explicit default row, or with a fact combination no row and no default covers, SHALL fail generation.

#### Scenario: Route state unreadable
- **WHEN** the notifier route state fact is absent because the route record could not be read
- **THEN** gate 11 refuses with a reason naming the missing fact, and no other gate's pass can stand in for it

#### Scenario: A table that can fall through
- **WHEN** a table is submitted whose rows leave a fact combination uncovered and whose default row is missing
- **THEN** generation fails and no module is produced from it

### Requirement: Parity is proven by one shared corpus

Each domain SHALL have one fixture corpus of fact sets with expected verdicts and expected reason codes, written from the domain's source specs. The Python test suite and the web test suite SHALL both run the same corpus against their generated module, and a disagreement between the runtimes on any case SHALL fail both suites. The corpus SHALL cover every scenario in the domain's source specs and every ruling the table transcribes.

#### Scenario: The runtimes diverge
- **WHEN** a generator change makes the TypeScript module allow a case the Python module refuses
- **THEN** the shared corpus case for those facts fails in both suites, and the change cannot merge

#### Scenario: A row without evidence
- **WHEN** a table change adds or alters a row
- **THEN** the change is incomplete until the corpus gains the cases that pin the row's verdict and reasons

### Requirement: Domain 1 — merge and notifier gate decisions

The merge/notifier domain SHALL encode the eleven merge gates with the semantics `autonomy/gates.py` has today, including that a gate whose inputs cannot be read fails, extended with gate 11's route facts from the notifier-proof spec: route state (UNPROVEN, PROVEN, DEGRADED, UNKNOWN) at the current config generation, the observation label, consent state and generation, and a typed merge ask's scope and grant window. UNKNOWN route state SHALL refuse. A `provider_accepted` observation at the current generation SHALL make the route PROVEN for gate 11 in Phase 1, labelled as provider acceptance. A typed, scoped merge ask within its grant window (the earlier of 24 hours and any existing authority's expiry) SHALL be decidable as an allow; prose SHALL NOT be a fact this domain accepts as an ask.

#### Scenario: Provider acceptance proves the route
- **WHEN** the facts carry a `provider_accepted` observation at the route's current generation and consent in force
- **THEN** gate 11 allows, with the provider-acceptance reason recorded, and every other gate still applies

#### Scenario: An old success after a config change
- **WHEN** the only proof fact is a `provider_accepted` observation from before the current config generation
- **THEN** gate 11 refuses: the proof does not bind to the current route

#### Scenario: A prose instruction offered as a merge ask
- **WHEN** the facts carry an owner's prose answer instead of a typed, scoped ask
- **THEN** the domain returns no merge allow from it; prose is advice, and only domain 3 can say what an answer authorizes

### Requirement: Domain 2 — cost-cap bounds verdicts consume the registry

The bounds domain SHALL judge a proposed spend against facts that carry, per bound, the atomic-admission registry entry (bound identity, cap, window rule, scope identity and registry version) and the committed figure computed by that spec's shared rule. The module SHALL NOT compute committed spend, read the ledger, or redefine a bound's cap, window or scope. A refusal SHALL name the bound that failed. A fact set carrying a registry version the table does not know SHALL refuse with `registry_version_unknown`.

#### Scenario: The tenant bound fails
- **WHEN** the facts carry a proposed spend whose project bound passes but whose committed-plus-proposed figure exceeds the tenant bound's cap as registered
- **THEN** the verdict refuses and names the tenant bound, in both runtimes

#### Scenario: A registry the table has never seen
- **WHEN** the facts carry a registry version newer than the table knows
- **THEN** the verdict refuses with `registry_version_unknown` rather than judging against a stale registry

#### Scenario: A display-only figure is not a bound
- **WHEN** the facts carry the HQ weekly budget figure, which the registry records as display-only
- **THEN** no bound verdict is derived from it; it is not among the bounds judged

### Requirement: Domain 3 — owner-answer effects

The answer domain SHALL decide which effect, if any, an owner answer authorizes, from the typed answer, its recorded target binding (tenant, canonical project id, question id and revision, and the exact decision, PR and head where relevant), its recorded qualifications, and current authority. Only a typed, scoped, unqualified answer whose binding is current SHALL yield its named effect. Prose, conditional or qualified answers SHALL yield `no_effect` with the `advice_only` reason. A stale, withdrawn, superseded or foreign binding SHALL yield `no_effect` with `target_not_current`. A legacy answer recorded before typed asks existed SHALL never be replayed as an authorization.

#### Scenario: A typed scoped merge ask
- **WHEN** the facts carry a typed merge ask bound to an exact PR and head, within its grant window, with authority in force
- **THEN** the verdict names the merge effect for that PR at that head, and for nothing else

#### Scenario: "Merge it" in prose
- **WHEN** the facts carry the owner's prose reply "merge it" on a question thread
- **THEN** the verdict is `no_effect`/`advice_only`: the reply is recorded as advice and authorizes no merge

#### Scenario: A conditional yes
- **WHEN** the facts carry an answer of "release only if tests pass"
- **THEN** the verdict is `no_effect`/`advice_only`; no condition is inferred or evaluated from prose

#### Scenario: The head moved after the ask
- **WHEN** a typed merge ask names a head that is no longer the PR's head
- **THEN** the verdict is `no_effect`/`target_not_current`, and the ask is not applied to the new head

### Requirement: No effect without a verdict, once a domain is flipped

Once a domain is flipped to enforcement, every effect site in that domain SHALL present a verdict from the current table version for the facts it acts on before effecting, and SHALL record the verdict, its reasons and its table version with the effect's existing receipt. An effect site handed a verdict from a stale table version SHALL refuse to act on it. Before the flip, the hard rule SHALL bind only the domain's already-wrapped sites, and the domain's rollout status SHALL be recorded in its table file.

#### Scenario: A merge attempted on a stale verdict
- **WHEN** a merge dispatch presents a verdict generated under an older table version than the current one
- **THEN** the dispatch refuses and re-decides under the current version before any merge

#### Scenario: An auditable allow
- **WHEN** a crew merge is effected under domain 1 after its flip
- **THEN** the merge receipt records the verdict, the reason codes and the table version that allowed it

### Requirement: Shadow before enforcement, per domain

Before a domain flips, its policy verdicts SHALL run in shadow: computed beside the existing deciding path, written to a separate shadow record, and never producing an effect, a hold or a cost. Every disagreement between the shadow verdict and the deciding path SHALL be logged with both verdicts and both reason sets. A domain SHALL flip only on Sidd's explicit approval for that domain, and the flip change SHALL delete the hand-written path it replaces. Shadow records SHALL be labelled shadow in storage and SHALL NOT be rendered as decisions.

#### Scenario: Shadow disagrees with the old gate
- **WHEN** the shadow verdict refuses a merge the existing path allows
- **THEN** the existing path's decision stands for that merge, the disagreement is logged with both verdicts and reasons, and nothing about the merge changes

#### Scenario: The flip
- **WHEN** Sidd approves domain 1's flip and the flip change merges
- **THEN** the generated module decides gate evaluations and the hand-written web gate copy is deleted in the same change; no surface keeps a second rule

### Requirement: Rollback is a table revert

Reverting a table file and regenerating SHALL restore the previous verdicts for future decisions, with no data migration and no stored state to unwind. Effects already taken under an earlier table version SHALL stand, with that version recorded on their receipts.

#### Scenario: A bad row ships
- **WHEN** a flipped domain's new row produces wrong refusals
- **THEN** the table is reverted, both modules regenerate at the earlier version, and merges allowed under the bad version remain merged with its version on their receipts
