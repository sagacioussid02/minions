# Tasks

- [x] F0 (Claude, Jan 1 03:02Z, read-only): hosting inventory recorded on the private thread; summary in design.md.
- [ ] F0 gaps (owner's accounts): see design.md F0.
- [ ] F1. The watch stores raw bytes, sha256, headers, URL and fetch tool. A capture without raw bytes is a transcription.
- [ ] F2. Add the structured serve receipt per `/api/cost` response, keyed by request id. No migration.
- [ ] F3. Add the per-bucket vector and aggregate digest from one snapshot, and `minions cost verify` (read-only, dry-run). Tests: captured swapped split, label permutation with same totals, concurrent append (stale), signed corrections and superseded estimates, null or shared labels, another tenant.
- [ ] F4. Body signature, after Sidd's yes on the new secret.
- [ ] F5. Settings recommendations for Sidd (on the private thread).
