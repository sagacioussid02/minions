# Tasks: Crew Room (#752)

No implementation starts until this spec has the 3-way green flag (Claude
ready, Dot no open probes, Muse verified). One PR per task, based on `main`.
Consent, caps, cadence, crons, merge gates and settings stay as they are.

- [ ] **0. Spec.** This change.
- [ ] **1. Prerequisite: #749 ruling-authorization repair.** Standalone, not
  part of the room. Low to medium risk.
- [ ] **2. Room timeline (R-1).** Read-only HQ view over `activity_log` and
  the records it references, templated voice, collapsed sweeps,
  last-observed versus completed, paged. Low risk.
- [ ] **3. Inline scoped answers (R-2).** Same answer record as Decisions,
  exact binding, version check, idempotent action receipt. If the receipt
  needs a table, its migration is the owner's to apply. Medium risk.
- [ ] **4. Crew voice from sources (R-3).** Seat context from the pinned
  baseline, lessons and suggestions; owner messages through the existing chat
  path and cost ledger. Medium risk.
- [ ] **5. V2, separate specs:** meeting requests with minutes receipts, and
  bounded steering with an impact preview.

## Fixtures every implementation PR keeps green

- another tenant's events never appear, whatever the project name or URL;
- a line cannot be attributed to a seat that did not record the event
  (no spoofed agent);
- a duplicate answer, a second tab or a reconnect applies exactly once;
- a stale card (answered elsewhere, re-asked or withdrawn) is refused with
  the current card;
- a room message never counts as an approval, merge, hold release, budget,
  autonomy or destructive yes;
- a room message never stalls a sprint, and work continues with the owner
  absent;
- a job seen starting and never seen finishing reads "last seen running",
  never "done".
