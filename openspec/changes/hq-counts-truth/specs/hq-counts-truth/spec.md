## ADDED Requirements

### Requirement: Every published count is registered with one definition

Every count published on any HQ surface SHALL have exactly one entry in the definitional registry, holding a stable count id, one definition in one sentence, the authoritative store and the single computing code path, the unit, the window, the scope, the owner surface, and the labels it may be published under. Two different definitions SHALL NOT be published under one label. Two definitions MAY coexist only under distinct labels. A count with no registry entry SHALL NOT be published.

#### Scenario: Two predicates under one label
- **WHEN** a headline counter counts only sync-confirmed PRs while the PR list under the same "Open PRs" label lists every row
- **THEN** the two publish under distinct registered labels (confirmed and listed), or the counter adopts the list's registered count — never both under one label

#### Scenario: An unregistered count appears
- **WHEN** a surface introduces a count with no registry entry
- **THEN** the check suite fails and the count is registered and labelled before it is shown

### Requirement: Each count has one canonical read model

Each registered count SHALL be computed by exactly one code path against its authoritative store, and every surface SHALL publish the value from that path rather than re-deriving it. A surface needing a different number SHALL register a different count. Derived or materialized copies SHALL be labelled as derived and SHALL carry the snapshot identity of the canonical read they were taken from.

#### Scenario: A surface re-derives a registered count
- **WHEN** a surface computes its own variant of a registered count from the underlying tables
- **THEN** the variant is registered as its own count with its own label, or the surface is changed to read the canonical value

#### Scenario: A retained last-known payload
- **WHEN** a panel keeps showing a previous response after a failed refetch
- **THEN** it renders with the original snapshot identity and its age, as a derived copy — never as the current count

#### Scenario: A Replay as-of figure
- **WHEN** an as-of query approximates what a past moment would have shown
- **THEN** it publishes as an approximation with its as-of, never as the live registered count

### Requirement: Every count carries its snapshot identity

Every response carrying one or more registered counts SHALL carry a counts-provenance block with the tenant fingerprint, the canonical scope the counts are bound to, the database clock at the read (`source_at`), a snapshot id computed as a versioned digest over the tenant fingerprint, scope, `source_at`, registry version and the canonical per-count vector, the deployment id, the commit, the request id, and per count its count id and definition registry version. Two readings with the same snapshot id SHALL be treated as readings of the same state.

#### Scenario: Comparing two surfaces
- **WHEN** two surfaces show different values for the same count id
- **THEN** their snapshot ids are compared first: equal ids make the disagreement a serving defect by construction; different ids make it two states, not yet a contradiction

#### Scenario: A repo-bound count compared tenant-wide
- **WHEN** a count bound to one repo is compared against a count bound to the whole tenant
- **THEN** the scopes in their provenance blocks differ and the comparison is rejected as not same-snapshot

### Requirement: The counts fence never serves a disagreeing value

A counts response SHALL be assembled from the canonical read model in one snapshot. Where a surface still derives a value of its own, that value SHALL be compared per count id against the canonical value from the same snapshot before serving. On agreement the value SHALL be served with its snapshot identity. On disagreement the canonical value SHALL be served, the response SHALL be marked degraded for that count, and one fence log line SHALL record the surface, the count id, both values and the snapshot id; the disagreeing value SHALL NOT be served. On failure of the canonical read the count SHALL be served as unavailable — never a retained stale value presented as current and never a fabricated zero — and unrelated counts in the same response SHALL keep working.

#### Scenario: A surface derivation disagrees
- **WHEN** a surface's own derivation differs from the canonical value in the same snapshot
- **THEN** the canonical value is served, the response is marked degraded for that count, and the fence log records both values

#### Scenario: The canonical read fails
- **WHEN** the authoritative store cannot be read for a count
- **THEN** that count is served as unavailable, with no stale or zero substitute, and the response's other counts are unaffected

#### Scenario: A response mixing two snapshots
- **WHEN** parts of one response would be read at different moments (a server-rendered strip and a client poll of the same counts)
- **THEN** the response is assembled from one snapshot, and refresh polls carry and compare snapshot ids rather than silently replacing parts

### Requirement: Correct-by-design counts publish their definitions

A registered count whose definition makes it look inconsistent with another published count SHALL carry a looks-like note in the registry, and its owner surface SHALL render the definition, or a faithful short form, where the number appears, whenever the two counts can be mistaken for summands of each other or for the same count. A count SHALL NOT be changed to reconcile it with a count it was never defined to reconcile with.

#### Scenario: NEEDS YOU and its parts
- **WHEN** the NEEDS YOU headline (pending approvals plus waiting questions) is displayed beside the merge-request figure
- **THEN** merge requests are presented as the separate registered count they are, not as a part of the total, and the headline's definition is discoverable on the surface — the total itself is unchanged

#### Scenario: Sentry's two inventories
- **WHEN** the Sentry page shows probe-sample projects and deployment-discovered monitoring targets
- **THEN** they publish as two counts under two labels (probed projects; monitored sites), and neither is presented under the other's label or a shared unqualified "sites"

#### Scenario: Crew numbers with different windows
- **WHEN** seats active in five minutes, people present, and registered profiles are all displayed
- **THEN** each publishes under its own label with its window stated, and none is presented as an unqualified crew total

### Requirement: A flip claim needs the four bound artifacts

A claim that a layer invented, dropped or altered a count SHALL be settled only from four artifacts captured together and bound to each other: the raw response (bytes, sha256, headers, fetch path, under the spend fence's capture discipline); the rendered surface as displayed, with its label; the correlated serve receipt for the same request id; and the same-snapshot canonical identifiers (tenant fingerprint, exact repo or scope, `source_at`, snapshot id, and the registry version of each disputed count's definition). A comparison SHALL report match, diverged (artifacts complete and bound, a value differs), or unverifiable (any artifact missing or snapshots not comparable). No layer SHALL be blamed — in a report, an issue, or a repair — until the four artifacts isolate it. A claim filed without them SHALL be recorded as an observation, labelled as such.

#### Scenario: A count flips between two watches
- **WHEN** two watches report different values for one count id and either capture lacks raw bytes, the rendered surface, the serve receipt, or the snapshot identifiers
- **THEN** the finding is recorded as an observation and reported unverifiable, and no layer is named as the cause

#### Scenario: A complete capture disagrees with the canonical read
- **WHEN** all four artifacts are bound and the served value differs from the canonical read of the identified snapshot
- **THEN** the comparison reports diverged, naming the count id and the serving step the receipt identifies — and no wider claim about other layers

#### Scenario: A missing serve receipt
- **WHEN** no receipt exists for a request because retention lapsed, the log write failed, or the build is uninstrumented
- **THEN** the comparison reports unverifiable, never that the response was not served by this deployment

### Requirement: A count and the list it counts are one read

Where a registered count counts a list the owner can open, the count and the list's first page SHALL come from the same canonical read in the same snapshot, and the list SHALL be rendered server-side first with client polling as refresh only. A malformed row SHALL degrade to a marked row in the list and SHALL be excluded from the count by the count's own predicate; it SHALL NOT blank the list, fail the whole response, or leave the count counting rows the list cannot show.

#### Scenario: One malformed question row
- **WHEN** one waiting-question row fails validation while 33 valid rows stand
- **THEN** the Decisions list renders the 33 with the malformed row marked, and the waiting count agrees with the list it counts

#### Scenario: The list is still loading
- **WHEN** a page's client refresh has not yet returned
- **THEN** the server-rendered list and count from the page's own snapshot are what the owner sees — never an absent section beside a live count
