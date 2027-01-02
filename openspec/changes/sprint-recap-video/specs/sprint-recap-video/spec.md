## ADDED Requirements

### Requirement: Pinned, evidence-bound recap record
The system SHALL build a sprint recap only for a closed sprint, keyed by canonical tenant, project and repo ids and the immutable sprint id and close cutoff, from stored rows only, and SHALL pin it by content hash, schema version and as-of time. The system SHALL NOT invent, estimate or call a model for any field. Each section SHALL be `verified` with evidence ids, `verified_empty`, or `unavailable` with a reason, and a scene SHALL show unavailable data as unavailable, never as zero or success.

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

#### Scenario: Setting off or access revoked
- **WHEN** `videos.enabled` is off, a grant is revoked, or the project is deleted
- **THEN** every read, range request and share token for it fails, and queued exports are cancelled

#### Scenario: Unsafe stored text
- **WHEN** a stored turn or retro line contains a secret-shaped value or a URL
- **THEN** the record holds it only as redacted plain text and no renderer fetches it

### Requirement: Off by default, fail closed on license
Every video button, route and render SHALL be unavailable unless `videos.enabled` is true; it SHALL default to false and SHALL NOT be turned on until the owner records a license basis.

#### Scenario: No license basis
- **WHEN** the owner tries to turn videos on with no recorded license basis
- **THEN** the setting stays off and the screen names what is needed

### Requirement: Playback without rendering
HQ SHALL play a pinned recap in the browser with the Remotion Player, loaded only on demand, with shared bundle sizes and existing page metrics checked against a baseline.

#### Scenario: Watch recap
- **WHEN** an authorized owner presses Watch recap on a closed sprint with videos on
- **THEN** the Player plays the pinned record with no server render and no stored file

### Requirement: Admitted, idempotent export
An MP4 render SHALL start only after an atomic durable claim on its identity (tenant, project, subject, record hash, composition version, resolution, locale, asset revision), budget admission with hard ceilings, and the project's cloud-render consent. Unknown outcomes SHALL be reconciled before any bounded retry, and sprint close SHALL NOT wait on a render.

#### Scenario: Two simultaneous clicks
- **WHEN** two export requests for the same identity arrive together
- **THEN** one claim is taken and one sandbox runs

#### Scenario: Crash after sandbox creation
- **WHEN** the worker stops after creating a sandbox
- **THEN** the next pass reconciles the sandbox and Blob state before any retry, stops the sandbox, and records the actual cost

#### Scenario: Budget hold
- **WHEN** admission finds the budget held or a cap reached
- **THEN** no sandbox is created and the user sees the reason

### Requirement: Private, expiring sharing and bounded retention
Sharing SHALL be a separate owner action with a preview of the exact content and a scoped, expiring, revocable token, never a raw storage URL, with private no-store caching and an audit line. Exported files SHALL be deleted after the retention period unless the owner opted in to longer, with idempotent delete receipts.

#### Scenario: Retention
- **WHEN** an exported file, partial file or scratch object is past retention
- **THEN** it is made inaccessible, then deleted with a receipt, and an unknown delete failure stays visible until reconciled

### Requirement: Faithful meeting video
The 3D meeting video SHALL render only completed meetings from stored turns under a deterministic time and character budget, keep speakers in chronological order with exact excerpts, show each omission visibly, and leave the live and replay routes' visible behavior unchanged.

#### Scenario: Large crew
- **WHEN** a meeting with 20 or more seats would exceed the budget
- **THEN** the video stays within 90 seconds, shows how many turns were omitted at each gap, and links the full transcript for viewers who may see it

#### Scenario: Live route unchanged
- **WHEN** the live 3D route plays an in-progress meeting after the scene split
- **THEN** turns arrive through `useMeetingFeed` with the same ordering, de-duplication and reconnect behavior as before
