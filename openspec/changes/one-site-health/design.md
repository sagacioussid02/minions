# Design: one site health (#300)

## D1. `siteState()`

`lib/sentry.ts`:

```ts
type SiteState =
  | { kind: "not_set_up"; hint: string }                 // no targets
  | { kind: "waiting"; projects: string[] }              // targets, no samples yet
  | { kind: "up"; green: number; total: number }
  | { kind: "down"; project: string; detail: string; more: number }
  | { kind: "cert"; project: string; days: number };
export function siteState(health: SiteHealth, targets: SentryTarget[], now?: Date): SiteState
```

- `total` counts monitored targets, i.e. those where `monitoredUrl(t)`
  isn't null. It doesn't count projects that happen to have samples.
- A target with no samples is `waiting`. It is never counted green.
- Samples for a project that no longer has a target are ignored: the
  target was removed and its old samples are history.

`siteTile()` (Home) becomes a rendering of `siteState()`, so its current
behaviour is kept and its tests still pass.

## D2. Sidebar

- `Sidebar` takes `initialSiteHealth` and `initialTargets` from
  `app/hq/page.tsx`, which already loads both.
- `SentryTile` renders `siteState()`. Its refetch calls `/api/site-health`,
  which returns `{ health, targets }` so both refresh together.
- On a refetch error, TanStack Query keeps the last data, and the tile adds
  "couldn't refresh". The tile never renders without data.

## D3. Seed audit (#166 overlap)

A test asserts that no `useQuery` in `components/` seeds `initialData` with
an empty literal (`[]`, `{ projects: [] }`, zeros) for data the page
already loads on the server. It does this by grepping for the pattern. For
cost, it confirms `/api/cost` and the server render both use
`costSummary()`. Both already do; the test pins it.

## Risks

- **`/api/site-health` shape change.** It's only consumed in this repo
  (Sidebar and `SiteHealthPanel`). Both move in the same PR.
