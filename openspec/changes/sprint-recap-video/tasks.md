# Tasks

Each stage is approved separately by the owner (design D9). Each PR is
reviewed by Dot and merged by the owner. Optional; not a beta blocker.

## Stage 1: pinned recap record and Player (no cloud rendering)
- [ ] 1.1 Video settings, default off, fail closed on license basis (D6, D8)
- [ ] 1.2 `SprintRecap` schema with section states; `buildSprintRecap()` from stored rows; pinning by hash (D1)
- [ ] 1.3 Authorization in the query and redaction allowlist (D2)
- [ ] 1.4 Fixtures: zero vs unreadable, late merge, superseded goal, rolling vs window, same-name repos, forged id, unauthorized project, unsafe text (D1, D2)
- [ ] 1.5 Recap route, 404 before any read when off (D2)
- [ ] 1.6 Add `remotion` and `@remotion/player`; `SprintRecap` composition, captions only (D3)
- [ ] 1.7 Watch recap button and lazy Player; bundle and page-metric baseline check (D3)

## Stage 2: export, sharing, retention (owner decisions 1 to 3, consent, spike yes)
- [ ] 2.1 Render store with claim and outbox (3-file pattern; migration number from the owner) (D4)
- [ ] 2.2 Budget admission, ceilings and caps; consent checks (D4)
- [ ] 2.3 Sandbox render of the sanitized record only; reconcile, bounded retry, digest check, cost record (D2, D4)
- [ ] 2.4 Tenant-checked file route; share preview and tokens; audit; no-store (D2)
- [ ] 2.5 Retention and deletion lifecycle with receipts (D5)
- [ ] 2.6 Acceptance fixtures from D4 and D5; one measured spike render on the owner's yes

## Stage 3: meeting video
- [ ] 3.1 Spike: `Html` cards and software WebGL in a cloud render (D7)
- [ ] 3.2 Split `Meeting3D.tsx` into `MeetingScene` plus drivers; live and replay metrics baseline (D7)
- [ ] 3.3 Pacing budget with visible omissions; `MeetingRecap` composition; fixtures from D7
