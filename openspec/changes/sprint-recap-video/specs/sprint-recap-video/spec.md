## ADDED Requirements

### Requirement: Pinned, evidence-bound recap record
The system SHALL build a sprint recap only for a closed sprint, keyed by canonical tenant, project and repo ids, the immutable sprint id and close cutoff, and an audience scope digest of every included item and its visibility class, from stored rows only, and SHALL pin it by content hash, schema version and as-of time in a durable store, created only by an authorized request and never by a read or a schedule. The video SHALL show its as-of time and the source revisions it cites. The system SHALL NOT invent, estimate or call a model for any field. Each section SHALL be `verified` with evidence ids, `verified_empty`, or `unavailable` with a reason, and a scene SHALL show unavailable data as unavailable, never as zero or success.

#### Scenario: Open sprint
- **WHEN** a recap is requested for a sprint that is not closed
- **THEN** no pin is created and the route returns 404

#### Scenario: Retro not written or stale
- **WHEN** the sprint's retro is `pending` or `unverified`, or a newer written retro exists
- **THEN** the Retro section is `unavailable` with that reason, or marked stale, and never shown as the current written retro

#### Scenario: Read does not create
- **WHEN** a recap is fetched with a read request and no pin exists
- **THEN** nothing is written and the response says no recap has been built

#### Scenario: Zero shipped vs unreadable
- **WHEN** one closed sprint's close receipts were read completely and list no merged PR, and another's receipts could not be read
- **THEN** the first record's Shipped section is `verified_empty` and says no work shipped, and the second's is `unavailable` with reason `unreadable`

#### Scenario: Late merge
- **WHEN** a PR from the sprint merged after the close cutoff
- **THEN** it is listed as late with its merge date and not counted as shipped in the window, and the original floor verdict is shown unchanged beside any later correction

#### Scenario: Rolling metrics before the close snapshot exists
- **WHEN** a closed sprint has no close KPI snapshot
- **THEN** the Scoreboard shows project health labeled rolling, with its actual interval, sample count and target or no target, and never as the sprint's KPIs

#### Scenario: Next goal
- **WHEN** the next sprint has no approved revision, or its goal was superseded
- **THEN** the Next scene says the next plan is not approved yet, or shows the current approved revision's goal, never a goal matched by display number alone

#### Scenario: Same-name repositories
- **WHEN** two projects have repositories with the same name
- **THEN** each record cites only its own project's and repo's rows

#### Scenario: One record for viewer and export
- **WHEN** a recap is played and later exported
- **THEN** both read the same pinned record by hash, and a rebuild produces a new record rather than changing the pinned one

### Requirement: Authorization and safe content on every read
Every recap or video read, status, poll, range request, download, delete and share SHALL authorize the signed-in subject on the exact tenant, project, repo and sprint or meeting and on each item's visibility, enforced in the query before data is read. The record SHALL contain only allowlisted, redacted plain text and fixed in-repo assets.

#### Scenario: Forged or unauthorized id
- **WHEN** a user requests a recap by a forged id, or for a project in the same tenant they are not authorized on
- **THEN** the route returns 404 and reads no row of that project

#### Scenario: Different grants in one project
- **WHEN** owner A pins a recap that includes a private item, and viewer B in the same project is not authorized on that item
- **THEN** B's read of A's pin is refused, and B can build a pin scoped to B's own grants

#### Scenario: Grant revoked after pinning
- **WHEN** a viewer's grant on an included item is revoked after a pin was made
- **THEN** that viewer's reads of the pin, its export file and any share token for it fail

#### Scenario: Share token without a session
- **WHEN** a share token is opened by a subject who is not signed in, or is signed in but not authorized on every included item
- **THEN** the read is refused; a token adds no access of its own

#### Scenario: Setting off or access revoked
- **WHEN** `videos.enabled` is off, a grant is revoked, or the project is deleted
- **THEN** every read, range request and share token for it fails, and queued exports are cancelled

#### Scenario: Unsafe stored text
- **WHEN** a stored turn or retro line contains a secret-shaped value or a URL
- **THEN** the record holds it only as redacted plain text and no renderer fetches it

### Requirement: Off by default, fail closed on license
Every video button, route and render SHALL be unavailable unless `videos.enabled` is true; it SHALL default to false, SHALL NOT be turned on until the owner records a license basis, and the basis SHALL be checked at each playback, export and share. A license key SHALL be kept only as a server-side secret reference.

#### Scenario: No license basis
- **WHEN** the owner tries to turn videos on with no recorded license basis
- **THEN** the setting stays off and the screen names what is needed

#### Scenario: License basis expired
- **WHEN** the recorded license basis has expired or been withdrawn
- **THEN** playback, export and sharing are refused until it is renewed

### Requirement: Playback without rendering
HQ SHALL play a pinned recap in the browser with the Remotion Player, loaded only on demand, with shared bundle sizes and existing page metrics checked against a baseline.

#### Scenario: Watch recap
- **WHEN** an authorized owner presses Watch recap on a closed sprint with videos on
- **THEN** the Player plays the pinned record with no server render and no stored file

### Requirement: Admitted, idempotent export
An MP4 render SHALL start only from an authorized request by a subject authorized on every included item, or at sprint close when the owner gave the separate auto-render consent, and only after an atomic durable claim on its identity (tenant, project, subject, record hash, audience scope digest, composition version, resolution, locale, asset revision), budget admission with hard ceilings, and the project's cloud-render consent. Authority, license basis, consent, version and caps SHALL be re-checked at the outbox claim and before each external effect. The render sandbox SHALL receive only the sanitized pinned record, SHALL be stopped at the end, and SHALL leave a teardown and actual-cost receipt even on abort; output SHALL be accepted only with a verified playable digest. Unknown outcomes SHALL be reconciled before any bounded retry, and sprint close SHALL NOT wait on a render. A cloud spike in any stage SHALL need a one-off owner approval and the same admission.

#### Scenario: Two simultaneous clicks
- **WHEN** two export requests for the same identity arrive together
- **THEN** one claim is taken and one sandbox runs

#### Scenario: Crash after sandbox creation
- **WHEN** the worker stops after creating a sandbox
- **THEN** the next pass reconciles the sandbox and Blob state before any retry, stops the sandbox, and records the actual cost

#### Scenario: No authorized trigger
- **WHEN** an export is requested by an unauthorized subject, or sprint close arrives with auto-render consent off
- **THEN** no claim is taken and no sandbox is created

#### Scenario: Revoked mid-job
- **WHEN** the setting is turned off, consent is withdrawn or the requester's grant is revoked after the claim
- **THEN** no further effect is made, possibly-sent effects are reconciled, the sandbox is stopped and the actual cost is recorded

#### Scenario: Reuse of a finished file
- **WHEN** a finished file exists for the same identity
- **THEN** it is served only if the requester's permissions are current and its digest still matches; otherwise it is not served

#### Scenario: Budget hold
- **WHEN** admission finds the budget held or a cap reached
- **THEN** no sandbox is created and the user sees the reason

### Requirement: Private, expiring sharing and bounded retention
Sharing SHALL be a separate owner action with a preview of the exact content and a scoped, expiring, revocable token valid only for authenticated subjects authorized on every included item, never a raw storage URL, with private no-store caching and an audit line. Sharing with a public audience SHALL NOT be part of this change. Pinned records, exported files, partial files, scratch and share tokens SHALL be deleted after the retention period unless the owner opted in to longer, and at once on project or account deletion, with idempotent delete receipts.

#### Scenario: Project deleted
- **WHEN** a project is deleted
- **THEN** its pins, files and tokens become inaccessible at once and are deleted with receipts

#### Scenario: Retention
- **WHEN** a pinned record, exported file, partial file or scratch object is past retention
- **THEN** it is made inaccessible, then deleted with a receipt, and an unknown delete failure stays visible until reconciled

### Requirement: Faithful meeting video
The 3D meeting video SHALL render only completed meetings from stored turns under a deterministic time and character budget, keep speakers in chronological order with exact excerpts, show each omission visibly, and leave the live and replay routes' visible behavior unchanged.

#### Scenario: Large crew
- **WHEN** a meeting with 20 or more seats would exceed the budget
- **THEN** the video stays within 90 seconds, shows how many turns were omitted at each gap, and links the full transcript for viewers who may see it

#### Scenario: Live route unchanged
- **WHEN** the live 3D route plays an in-progress meeting after the scene split
- **THEN** turns arrive through `useMeetingFeed` with the same ordering, de-duplication and reconnect behavior as before
