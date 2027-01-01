# Tasks

- [x] F0 (Claude, Jan 1 03:02Z, read-only): hosting inventory recorded on the private thread; summary in design.md.
- [ ] F0 gaps (owner's accounts): see design.md F0. F1 and separately approved bounded F2 and F3 may proceed while these stay open.
- [ ] F1. The watch stores raw bytes, sha256, headers, URL and fetch tool. A capture without raw bytes is a transcription.
- [ ] F2. Add the structured serve receipt per `/api/cost` response, keyed by request id. No migration. Comparisons report match, diverged or unverified. Tests: an error response records null for unavailable fields and the exact error-body hash.
- [ ] F3a. Add the serve-time fence on every successful numeric response, zeros and negatives included: compare outgoing figures per identity against a same-snapshot grouped ledger result; unavailable on mismatch. Tests: actual route with a correct vector and permuted figures, a wrong all-zero response, a genuinely inactive tenant (zeros), activity with no cost rows (spend-data-missing), ledger-backed zeros for an active tenant (zeros), positive, cross-tenant.
- [ ] F3b. Add the per-bucket vector and aggregate digest from one snapshot, and `minions cost verify` (read-only, dry-run). Tests: captured swapped split, label permutation with same totals, causally identified append after agreeing figures (stale), already-wrong figures followed by an append (mismatch), unidentified append (unverifiable), permuted figures beside a correct vector (mismatch), backdated append and changed budget at unchanged counts (unverifiable), signed corrections and superseded estimates, null or shared labels, another tenant.
- [ ] F4. Detached body signature with a versioned key id and verifier registry, after Sidd's yes on the secret. Tests: post-sign mutation, replay (stale), wrong deployment or tenant, unknown key (unverified).
- [ ] F5. Settings recommendations for Sidd (on the private thread).
