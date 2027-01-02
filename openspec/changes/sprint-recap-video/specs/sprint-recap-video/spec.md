## ADDED Requirements

### Requirement: Recap record from stored rows only
The system SHALL build a sprint recap only for a closed sprint, from stored rows scoped to the tenant and project, and SHALL NOT invent, estimate or call a model for any field. A section with no source SHALL be absent from the record, and its scene SHALL be skipped.

#### Scenario: Sprint before the close snapshot exists
- **WHEN** a closed sprint has merged PRs and daily KPIs but no close KPI snapshot, carry-over references or per-seat view
- **THEN** the record holds the title, shipped PRs and KPIs marked as daily values, and omits carried work and seats

#### Scenario: Retro not written
- **WHEN** the sprint's retro is `pending` or `unverified`
- **THEN** the record has no retro section and the video shows no lessons

#### Scenario: Open sprint
- **WHEN** a recap is requested for a sprint that is not closed
- **THEN** no record is built and the route returns 404

#### Scenario: Another tenant's sprint
- **WHEN** a signed-in user requests a recap for a sprint in another tenant
- **THEN** the route returns 404 and reads no row of that tenant

### Requirement: Off by default
Every video button, route and render SHALL be unavailable unless the project's `videos.enabled` setting is true, and the setting SHALL default to false.

#### Scenario: Setting off
- **WHEN** `videos.enabled` is false
- **THEN** no Watch recap or Export MP4 button shows, and the recap and render routes return 404

### Requirement: Playback without rendering
HQ SHALL play a recap in the browser with the Remotion Player, loaded only on demand, and SHALL NOT grow the shared client bundles of existing HQ pages.

#### Scenario: Watch recap
- **WHEN** an owner presses Watch recap on a closed sprint with the setting on
- **THEN** the Player loads and plays the recap from the record, with no server render and no stored file

### Requirement: Export on request, served through HQ
An MP4 SHALL be rendered only when an authorized user requests it, or at sprint close only if the owner turned that on, and SHALL be stored privately and served only through a tenant-checked HQ route. A public link SHALL require a separate owner action per video.

#### Scenario: Same record twice
- **WHEN** an export is requested for a record whose hash already has a finished file
- **THEN** the existing file is served and no new render starts

#### Scenario: Retention
- **WHEN** an exported file is older than the retention period
- **THEN** the daily pass deletes it and the render row records the deletion

### Requirement: Meeting video from stored turns
The 3D meeting video SHALL show only seats and turns present in the meeting's stored record, captioned, with no synthesized voice, and the live 3D route SHALL keep its current feed and behavior.

#### Scenario: Long meeting
- **WHEN** a meeting's turns would run past 90 seconds
- **THEN** the video keeps the first and last turns and each seat's longest turn, in their original order

#### Scenario: Live route unchanged
- **WHEN** the live 3D route plays an in-progress meeting after the scene split
- **THEN** turns arrive through `useMeetingFeed` with the same ordering and de-duplication as before
