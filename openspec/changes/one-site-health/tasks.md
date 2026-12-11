# Tasks: one site health (#300)

Single chunk.

- [ ] `siteState()` in `lib/sentry.ts`; `siteTile()` renders it.
- [ ] `/api/site-health` returns `{ health, targets }`; `SiteHealthPanel` updated.
- [ ] `Sidebar` gets `initialSiteHealth` + `initialTargets`; `SentryTile`
      renders `siteState()`; refresh failure keeps the last state.
- [ ] Tests:
  - [ ] target + passing samples → "1 / 1" on both surfaces;
  - [ ] target with no samples → "waiting for first check";
  - [ ] no target → "not set up";
  - [ ] the sidebar's first render matches the Home strip;
  - [ ] no empty seeded `initialData` for server-loaded data.
- [ ] tsc, tenant-scoping check, web tests; the Vercel preview passes.
