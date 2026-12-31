# Tasks: Crew Room (#752)

No implementation starts until this spec has the 3-way green flag (Claude
ready, Dot no open probes, Muse verified). One PR per task, based on `main`.
Consent, caps, cadence, crons, merge gates and settings stay as they are.

- [ ] **0. Spec.** This change.
- [ ] **1. Prerequisite for R-2 only.** One shared transactional answer
  command for Decisions and the room (see design, R-2), standalone and not
  part of the room. The #749/#760 ruling-authorization repair is already
  merged. R-1 (task 2) does not depend on this and can ship first. Medium
  risk.
- [ ] **2. Room timeline (R-1).** Read-only HQ view over `activity_log` and
  the records it references, templated voice, collapsed sweeps,
  last-observed versus completed, paged. Low risk.
- [ ] **3. Inline scoped answers (R-2).** Same answer record as Decisions,
  exact binding, version check, idempotent action receipt. If the receipt
  needs a table, its migration is the owner's to apply. Medium risk.
- [ ] **4. Crew voice from sources (R-3).** Only after the #750 baseline, K-5
  scoped retrieval and #166 admission are proven. Server-bound seat context,
  cited replies, no claimed action without a receipt, a durable idempotent
  message claim with cost admission and reconciliation. Stays dark
  (unavailable, not degraded) until K-1/K-5 and a safe paid claim are
  proven. Medium risk.
- [ ] **5. V2, separate specs:** meeting requests with minutes receipts, and
  bounded steering with an impact preview. The room timeline does not
  deliver the real PO meeting or steering capability.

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
- a legacy event whose project or tenant cannot be proven never appears in
  any room; two same-named projects of one tenant, and a re-enrolled
  project, show only their own events;
- a spoofed role or activity payload, or a wrong PR or head, is refused;
- a late or duplicate event appears once, in source-time order;
- two tabs with different idempotency keys and different answers race and
  exactly one applies; a question updated between display and apply is
  refused; a wrong-project answer (#749) is refused; a request resumes
  exactly once;
- recorded job → PR → review and CI → merge → close shows with the exact
  head, and a lost receipt shows no phantom success;
- no duplicate billed turn after a failed response; a seat cites only the
  facts it was presented;
- 100 event updates make zero model calls.
