## ADDED Requirements

### Requirement: Every published count is registered with one definition

Every count published on any HQ surface SHALL have exactly one entry in the definitional registry, holding a stable count id, one definition in one sentence, the authoritative store and the single computing code path, the unit, the window, the scope, the concrete change watermark the count's source snapshot is taken from together with the membership-affecting input classes that watermark covers, whether the count is comparable across requests, the owner surface, the labels it may be published under, and the authoritative inclusion rule: the identity an item is counted under, the freshness any confirming evidence must carry, and the timestamp a window is measured from. A count whose authoritative store cannot supply a trustworthy change watermark SHALL be registered as not comparable across requests. Two different definitions SHALL NOT be published under one label. Two definitions MAY coexist only under distinct labels. A count with no registry entry SHALL NOT be published.

#### Scenario: Two predicates under one label
- **WHEN** a headline counter counts only sync-confirmed PRs while the PR list under the same "Open PRs" label lists every row
- **THEN** the two publish under distinct registered labels (confirmed and listed), or the counter adopts the list's registered count — never both under one label

#### Scenario: An unregistered count appears
- **WHEN** a surface introduces a count with no registry entry
- **THEN** the check suite fails and the count is registered and labelled before it is shown

#### Scenario: A distinction an earlier fix landed
- **WHEN** a migration step would publish confirmed-open and listed-open PRs, or probed and monitored Sentry targets, under one number for consistency
- **THEN** the distinctions remain registered and labelled as the separate counts they are — consistency is one definition per count, not one count per surface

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

### Requirement: Inclusion, identity and window are pinned per count

Each registered count SHALL be computed under its registry entry's authoritative inclusion rule. A pull request SHALL be identified by its normalized repo-plus-number; the number alone SHALL NOT key any count. Where a count rests on confirmed evidence, the entry SHALL state the confirming evidence and its required freshness; evidence that cannot be read — no access, or an incomplete upstream read — SHALL yield unconfirmed or unavailable, never absence. A merged-in-window count SHALL be measured from each PR's actual merge timestamp, never a sync, ingest or event timestamp. A zero SHALL be published only when the repo set behind the count is complete and the window's reads are verified; over an incomplete repo set or an unverified window the count SHALL be unavailable, not zero. The distinctions earlier fixes landed SHALL be preserved as registered distinctions: confirmed open, listed open, crew-approved, current-head green and pending among merge requests; Activity's raw records against Replay's grouped windows and cap; jobs active against recent history; Sentry probed against monitoring.

#### Scenario: The same PR number in two repos
- **WHEN** PR #5 is open in two different repos in the count's scope
- **THEN** the count treats them as two items under their repo-plus-number identities, and no read keyed on the number alone is used

#### Scenario: An incomplete upstream read
- **WHEN** the GitHub read behind a PR count fails partway or a repo in the scope cannot be accessed
- **THEN** the affected counts publish as unconfirmed or unavailable — never as a smaller complete count, and never as zero

#### Scenario: A merge counted at its sync time
- **WHEN** a PR merged before a window opened but was first synced inside the window
- **THEN** the merged-in-window count does not include it: the window is measured from the actual merge timestamp

#### Scenario: A zero over an unverified window
- **WHEN** a surface would publish "no merges since" a date while part of the repo set is unreadable
- **THEN** the count publishes as unavailable, not zero, until the repo set is complete and the window verified

### Requirement: Every count carries its snapshot identity

Every response carrying one or more registered counts SHALL carry a counts-provenance block holding two distinct identities. The **source snapshot identity** SHALL comprise the tenant fingerprint, the canonical scope the counts are bound to (tenant, project and repo set), the count's change watermark — the concrete authoritative generation or change marker named in the count's registry entry — the database clock at the read (`source_at`), carried as provenance only, the explicit window or cutoff, the registry version, the deployment id, the commit, and the request id; where counts in one response read different sources, the source identity SHALL be carried per count. The change watermark SHALL take a new value when, and only when, a membership-affecting input in its covered set changes; it SHALL NOT be a wall-clock time, a read time or a request timestamp, and neither `source_at`, the request id nor the time of a read SHALL be an input to the source snapshot identity or to any comparability claim: two readings whose covered inputs are unchanged SHALL carry equivalent source snapshot identities however far apart in time they were taken, and two readings SHALL NOT be treated as the same state, or as different states, on read time alone. Where a reading's change watermark is absent, unreadable, or not of the same generation scheme as the reading it is compared with, the readings SHALL be treated as not comparable — the comparison reports unverifiable — unless the comparison is established by independently reconstructed evidence meeting all of the following: the count's complete scoped input set re-derived from the authoritative stores — never copied from either reading's retained item identities or membership digest — for each reading's actual scope and window, with the provenance of each actual read recorded. A membership digest or item list copied from a computed answer SHALL NOT establish equivalence or divergence, and neither SHALL partial, truncated, sampled or unbound membership; where such a reconstruction is impossible or incomplete, the readings SHALL be treated as not comparable and the comparison SHALL report unverifiable. A count registered as not comparable across requests SHALL remain not comparable unless independently verified evidence of exactly this kind supports the independently scoped comparison. This exception governs cross-request comparison only; the bound same-response comparison under the evidence-protocol requirement is unaffected by it. The change watermark SHALL be defined over every input class that can change a count's membership — for PR counts: the PR observations, including newer verified closed observations that suppress stale opens; the dossier observations; the decisions; and the tenant project manifest's project-to-repo binding — so that a change in any one of them, with no change in the others, yields a different source snapshot identity; a sync generation over PR observations alone SHALL NOT stand as the source snapshot for a count whose membership also depends on the other classes. Where the authoritative store cannot fold an input class into the snapshot or watermark, readings whose membership depends on that class SHALL be marked not comparable — the comparison reports unverifiable — rather than treated as readings of the same state. The candidates and every change marker the snapshot is defined over SHALL be read in one consistent snapshot. The **output digest** SHALL be a versioned digest over the canonical per-count vector actually computed, and SHALL NOT be an input to any comparability claim. Two readings SHALL be treated as readings of the same state only when their source snapshot identities name equivalent input evidence (same scope, source snapshot or watermark, window and registry version), regardless of which count subsets each carries. Comparison SHALL be per count, over the count ids present in both readings: readings with equivalent source identity SHALL be treated as a serving defect by construction only where a shared count id carries a differing value or membership digest. Whole-vector output digests SHALL be compared only when the two readings carry the exact same count set and the exact same scope; differing subsets over the same source SHALL NOT be treated as a disagreement, and disjoint subsets SHALL NOT be treated as a disagreement. The canonical read SHALL retain, per count, the retained membership evidence: the stable identities of the items counted (for PRs, normalized repo-plus-number with head and status; for questions, row ids with receipt or status), bounded and digest-first with any truncation recorded, and a membership digest over those identities, under the spend fence's redaction and retention discipline and holding no raw tenant ids or secrets.

#### Scenario: Same evidence, different answer
- **WHEN** two readings carry equivalent source snapshot identity and one reports a different value or membership digest for a count id present in both
- **THEN** the disagreement is a serving defect by construction — it is never filed as two states

#### Scenario: Different count subsets, same evidence
- **WHEN** a headline response carries {open: 6, waiting: 2} and a list response carries {open: 6}, both read from the same source snapshot, window and registry version
- **THEN** the readings agree on their one shared count (open), the differing subsets and their necessarily different whole-vector digests are not themselves a contradiction, and had the list's open read 21 the shared count would be diverged

#### Scenario: Whole-vector digests over different sets
- **WHEN** two readings from equivalent source identity carry different count sets or different scopes, so their whole-vector output digests differ
- **THEN** the digests are not compared at all: only the per-count values and membership digests of the count ids both readings carry are compared, and disjoint subsets report no disagreement

#### Scenario: Same count, different membership
- **WHEN** two readings of a count agree on the number but their retained membership digests differ
- **THEN** they are different claims, not a match: the count is not treated as confirmed until the membership agrees

#### Scenario: Unchanged inputs agree across time
- **WHEN** two requests at different times read a count whose complete membership-affecting inputs are unchanged
- **THEN** the two readings carry equivalent source snapshot identities — their differing `source_at` values, request ids and read times are provenance, not a state difference — and agree on the count's canonical membership

#### Scenario: Same watermark, different read clocks, different value
- **WHEN** two readings of the open-PRs count carry the same change watermark — the same unchanged mirror generation — but were taken at different request times, and one reports open = 6 while the other reports open = 21
- **THEN** the readings are readings of the same state and the disagreement is diverged — a serving defect — never two states filed on the differing read times

#### Scenario: Watermark changed or unknown
- **WHEN** a reading's change watermark differs from the earlier reading's, or a reading carries no trustworthy watermark, or the count is registered not comparable across requests
- **THEN** the readings are not comparable and any dispute between them reports unverifiable, unless independently reconstructed evidence — the count's complete scoped input set re-derived from the authoritative stores for each reading's actual scope and window, with the provenance of each actual read — establishes equivalence or an actual contradiction; the retained membership evidence alone never does

#### Scenario: Unknown watermark, different retained lists
- **WHEN** two readings carry no comparable watermark — absent, unreadable or of different generation schemes — and their retained membership lists differ, six identities in one and twenty-one in the other, as a manifest rebind or a newer observation would produce
- **THEN** the comparison reports unverifiable: the differing lists are outputs of the two readings and prove neither divergence nor a culprit

#### Scenario: Unknown watermark, complete independent reconstruction
- **WHEN** two readings carry no comparable watermark, but the count's complete scoped input set is independently re-derived from the authoritative stores for both readings' actual scope and window, with the provenance of each actual read recorded, and the reconstruction shows the same inputs while one reading served 21 against the other's 6
- **THEN** the comparison reports diverged: the reconstruction, not either reading's retained evidence, establishes the contradiction

#### Scenario: A partial retained list that matches
- **WHEN** a reading's watermark is absent or changed and the only evidence offered for equivalence is a partial or truncated retained membership list that matches across the two readings
- **THEN** the comparison reports unverifiable — not a match and not equivalence: a partial list cannot show what both readings omitted

#### Scenario: A binding change with no PR event
- **WHEN** only the tenant project manifest's project-to-repo binding changes, with no PR event, and a count whose membership depends on that binding is read again — and likewise when a newer verified closed observation arrives that suppresses a stale open
- **THEN** the new reading carries a different source snapshot identity, or the comparison with the earlier reading is reported unverifiable — the two readings are never treated as the same state on an unchanged PR-sync generation alone

#### Scenario: The same count across two repos
- **WHEN** a count is read for each of two repos over the same window and the values happen to be equal
- **THEN** the scopes in their source identities differ and the readings are never merged or compared as one state

#### Scenario: A stale reading beside a refetch
- **WHEN** a retained earlier reading is displayed beside a fresh refetch of the same count
- **THEN** the two are compared only through their source identities: equivalent identity with different values is a defect; different identity is an older state, labelled with its age

#### Scenario: A repo-bound count compared tenant-wide
- **WHEN** a count bound to one repo is compared against a count bound to the whole tenant
- **THEN** the scopes in their provenance blocks differ and the comparison is rejected as not same-snapshot

### Requirement: The counts fence never serves a disagreeing value

A counts response SHALL be assembled from the canonical read model in one snapshot, and the fence SHALL verify the final serialized payload — the exact body to be sent, with its provenance block — against the canonical snapshot, per count id; verifying a helper's return value alone SHALL NOT satisfy the fence. On agreement the payload SHALL be served with its source snapshot identity. On a disagreement that verification locates in a value the canonical read supplies, the canonical value SHALL be substituted in the payload, the response SHALL be marked degraded for that count, and one fence log line SHALL record the surface, the count id, both values and the source snapshot identity; the disagreeing value SHALL NOT be served. A substituted payload SHALL be re-serialized and re-verified over its exact final bytes before it is served; if that re-verification fails or cannot be performed, the affected count SHALL be served as unavailable instead — a substituted value SHALL NOT be served on the strength of the pre-substitution verification. Where the final payload cannot be verified against the canonical snapshot — its provenance does not match the read it claims, or the verification itself fails or cannot be performed — the affected count SHALL be served as unavailable and the integrity evidence recorded; an unverified payload SHALL NOT be repaired into a numeric substitute. On failure of the canonical read the count SHALL likewise be served as unavailable — never a retained stale value presented as current and never a fabricated zero — and unrelated counts in the same response SHALL keep working. For a response mixing spend and counts, the spend figures SHALL remain under the spend fence's rules; nothing in this requirement weakens them.

#### Scenario: A surface derivation disagrees
- **WHEN** a surface's own derivation differs from the canonical value in the same snapshot and the final payload verifies with the disagreement located in that value
- **THEN** the canonical value is substituted, the payload is re-serialized and re-verified over its exact final bytes, and only then served — marked degraded for that count, with the fence log recording both values; if the re-verification fails, the count is served as unavailable instead

#### Scenario: The serializer publishes a different number
- **WHEN** the canonical read and its log record 6 open PRs but the final serialized body carries 21
- **THEN** the fence catches the payload, not the helper: the verified canonical value is served degraded, or the count is served unavailable — the 21 is never served as true

#### Scenario: Verification cannot be performed
- **WHEN** the final payload's provenance does not match the canonical read it claims, or the verification step itself fails
- **THEN** the affected count is served as unavailable with the integrity evidence recorded, and no numeric substitute is served on a guess

#### Scenario: The canonical read fails
- **WHEN** the authoritative store cannot be read for a count
- **THEN** that count is served as unavailable, with no stale or zero substitute, and the response's other counts are unaffected

#### Scenario: A response mixing two snapshots
- **WHEN** parts of one response would be read at different moments (a server-rendered strip and a client poll of the same counts)
- **THEN** the response is assembled from one snapshot, and refresh polls carry and compare source snapshot identities rather than silently replacing parts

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

#### Scenario: A dossier-only Decisions state
- **WHEN** the Decisions surface holds one pending dossier approval and no waiting sprint or work items
- **THEN** the dossier approval is presented in its own scope as the pending record it is, the sprint/work empty state is stated only for sprint/work, and no global "nothing waiting" line claims the whole surface; the dossier record is never presented as, or counted as, evidence of an open PR

### Requirement: A flip claim needs the four bound artifacts

A claim that a layer invented, dropped or altered a count SHALL be settled only from four artifacts captured together and bound to each other: the raw response (bytes, sha256, headers, fetch path, under the spend fence's capture discipline); the rendered surface as displayed, with its label; the correlated serve receipt for the same request id; and the same-snapshot canonical identifiers (tenant fingerprint, exact repo or scope, source snapshot identity, and the registry version of each disputed count's definition). The counts serve receipt SHALL bind the sha256 of the exact final body, the path, the request id and deployment, the status and content type, the scope and registry version, the source snapshot identity, and the canonical evidence digest, logged under the spend fence's redaction and retention discipline with no raw tenant ids or secrets. Byte equality and same-response correlation SHALL be kept distinct. The raw capture and the receipt SHALL be treated as describing the same bytes only when the capture's body hash equals the receipt's bound body hash. A capture and a receipt SHALL be treated as describing the same response when the capture is independently correlated to the receipt's request — by request id, exact deployment, path and capture boundary, each established independently of the body — whether or not the body hashes match; where a trusted receipt records one body hash and an independently correlated capture of that exact response carries a different one, the differing hash SHALL be treated as evidence of downstream or serving divergence, never as a reason to discard the capture. Where the capture's request or boundary authenticity is NOT independently established, or the receipt is missing or ambiguous, the comparison SHALL report unverifiable and SHALL name no culprit. The rendered surface SHALL be treated as correlated only when its displayed provenance matches that receipt. A comparison SHALL report match, diverged (artifacts complete and bound, a value — including the body hash under an established correlation — differs), or unverifiable (any artifact missing, unbound, correlation not independently established, or snapshots not comparable). No layer SHALL be blamed — in a report, an issue, or a repair — until the four artifacts isolate it. A claim filed without them SHALL be recorded as an observation, labelled as such.

#### Scenario: A count flips between two watches
- **WHEN** two watches report different values for one count id and either capture lacks raw bytes, the rendered surface, the serve receipt, or the snapshot identifiers
- **THEN** the finding is recorded as an observation and reported unverifiable, and no layer is named as the cause

#### Scenario: A complete capture disagrees with the canonical read
- **WHEN** all four artifacts are bound and the served value differs from the canonical read of the identified snapshot
- **THEN** the comparison reports diverged, naming the count id and the serving step the receipt identifies — and no wider claim about other layers

#### Scenario: A missing serve receipt
- **WHEN** no receipt exists for a request because retention lapsed, the log write failed, or the build is uninstrumented
- **THEN** the comparison reports unverifiable, never that the response was not served by this deployment

#### Scenario: Evidence that cannot be bound to the same bytes
- **WHEN** a rendered capture's body hash does not equal any serve receipt's bound body hash AND the capture's request and boundary authenticity are not independently established, or the displayed provenance matches no receipt
- **THEN** the comparison reports unverifiable — the unbound evidence is not promoted to a culprit

#### Scenario: A proven body divergence on one exact request
- **WHEN** a trusted serve receipt for request R, at an exact deployment and path, records the canonical body hash H6, and a capture of that exact response — independently correlated by R, the deployment, the path and the capture boundary — carries body hash H21
- **THEN** the differing hash is itself the evidence: the comparison reports diverged at the serving step the receipt identifies, and no layer beyond that step is named; had the request or boundary authenticity not been independently established, the same capture would report unverifiable

#### Scenario: Canonical 6 against a served 21
- **WHEN** on identical evidence the canonical read is 6 open PRs, a served response carries 21, and the capture is bound to the serve receipt — by body hash where the bytes are claimed equal, or by independently established request correlation where they differ
- **THEN** the comparison reports diverged for that count, and no layer beyond the serving step the receipt identifies is named

#### Scenario: A claimed two merges against a verified zero
- **WHEN** a surface claims 2 merges in a window whose canonical read — over a complete repo set, measured from actual merge timestamps — verifies zero, with the rendered card and raw receipt bound
- **THEN** the comparison reports diverged; had the repo set been incomplete or the window unverified, the canonical side would have published unavailable, not zero, and the claim would report unverifiable

### Requirement: A count and the list it counts are one read

Where a registered count counts a list the owner can open, the count and the list's first page SHALL come from the same canonical read in the same snapshot, and the list SHALL be rendered server-side first with client polling as refresh only. Eligibility for the count SHALL be decided by the count's registered predicate, never by the list's display schema. A row whose display fields are malformed but whose membership the predicate establishes SHALL remain in the count and SHALL appear in the list as a marked safe row, with the malformed part withheld. Where a row's membership or identity itself cannot be established, the surface SHALL be explicitly partial: the known count SHALL be published as the known count, the unreadable item(s) SHALL be shown as unknown, no falsely complete total SHALL be published, and no item SHALL be rendered as a target or offered an action on unverified identity. A paginated continuation SHALL be bound to the source snapshot identity of the read that produced the first page. Refresh and push updates SHALL dedupe stably by item identity; a response carrying an older source snapshot identity SHALL NOT overwrite a newer one, and a single rendered list SHALL NOT mix a count and rows from different generations.

#### Scenario: One malformed question row
- **WHEN** one genuinely waiting question row has a malformed display label while 33 valid rows stand
- **THEN** the waiting count reads 34, the Decisions list renders all 34 with the malformed row marked and its label withheld — the row is never dropped to make the count agree with the rendering

#### Scenario: The incident-shaped malformed row
- **WHEN** the waiting list holds 32 valid rows and one genuinely waiting row whose display label is malformed — the shape of the Decisions incident, where the server count already included the malformed row
- **THEN** the waiting count reads 33, the list renders all 33 with the malformed row marked, and dropping the malformed row to make the list render cleanly would read 32 against a true 33

#### Scenario: A row whose membership cannot be established
- **WHEN** a row's identity or membership is unreadable, so the read cannot establish that it is a waiting item or which item it is
- **THEN** the surface shows the known count as known and the item as unknown, publishes no complete total, and offers no rendering as a target and no action on the unverified item

#### Scenario: A late refresh from an older snapshot
- **WHEN** a poll or push response carrying an older source snapshot identity arrives after the surface has moved to a newer one
- **THEN** the older response does not overwrite the newer state, and count and list remain from one generation

#### Scenario: A paginated continuation
- **WHEN** the owner pages beyond the first page of a counted list
- **THEN** the continuation is read from the same source snapshot as the first page, or the list restarts at a newer snapshot whole — pages from two snapshots are never appended together

#### Scenario: The list is still loading
- **WHEN** a page's client refresh has not yet returned
- **THEN** the server-rendered list and count from the page's own snapshot are what the owner sees — never an absent section beside a live count
