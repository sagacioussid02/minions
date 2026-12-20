# minions — operator console

The web dashboard for [minions](../README.md): a live, watchable view of your autonomous AI engineering org. It's a [Next.js](https://nextjs.org) app (App Router, React 19, Tailwind) that reads the activity log + crew transcripts the orchestrator writes and renders them as a living workplace.

## What's in here

- **`/`** — the public landing page. Signed-in visitors are redirected to `/hq`.
- **`/demo`** — a zero-signup, read-only demo console rendered from sample data (no account, no database). On when `MINIONS_DEMO_MODE=1`, or automatically on a fresh clone with no database configured.
- **`/sign-in` / `/sign-up`** — Clerk auth pages. Sign-up lands new users on `/onboard`.
- **`/onboard`** — the 3-step setup wizard: connect repos via the minions GitHub App, configure each project, then answer the project dossier so the crew can plan a first sprint.
- **`/hq`** — HQ home: your named agents, their status, what they're working on, and the live activity river.
- **`/hq/meetings`** — the meeting feed. Every crew run shows as a round-table (2D) with agents, speaker highlighting, and a transcript; group rituals are surfaced separately from solo work.
- **`/hq/meetings/[run_id]/3d`** — the same meeting as a **3D round-table** (React Three Fiber), lazy-loaded so Three.js never touches the rest of the bundle.
- **`/hq/roster`** — the agent roster.
- **`/hq/sprint`** — the kanban/swimlane sprint board built from Decision Records + Tasks. This is where sprint plans (decision records) are approved or rejected.
- **Sidebar** — recorded estimated spend, project guidance, "Right now" counters, and a Questions-for-you inbox. Guidance is saved per project and used in future planning until edited or cleared; it does not approve the resulting work.

The weekly budget and any free-tier lifetime sandbox limit are separate.
Spend is an estimate based on recorded calls and may be incomplete, especially
for runs made before cost recording was enabled.
One-off crew requests are unavailable until their worker is implemented; use
project guidance for planning direction.

## Try the sample console

From `web/`, with no `.env.local` or exported Minions settings:

```bash
pnpm install
pnpm dev                          # → http://localhost:3000/demo
```

Open [`/demo`](http://localhost:3000/demo) directly. You don't need Clerk,
a database, a GitHub App, or an LLM key for the sample console. Without
Clerk keys, other application routes are unavailable. Sample data is on
by default when no database is configured and can be forced on or off
with `MINIONS_DEMO_MODE=1` or `MINIONS_DEMO_MODE=0`.

While the credential-free server is running, verify it with
`node scripts/check-demo.mjs 3000` (or add `off` when demo mode is disabled).

## Set up the live console

```bash
pnpm install
cp .env.example .env.local        # see below — this app's own env file, in web/
pnpm dev                          # → http://localhost:3000
```

Fill in `web/.env.local` (every variable is documented in [`.env.example`](.env.example)):

- `MINIONS_DATABASE_URL` — a [Neon](https://neon.tech) Postgres URL; the **same** database the Python crews write to. There is no separate web database.
- `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` + `CLERK_SECRET_KEY` — from a [Clerk](https://dashboard.clerk.com) application with **GitHub as the only enabled sign-in method**.
- The GitHub App used for repo access is configured once by the founder/operator in-app at `/admin/github-app` (one-click manifest flow, stored in Postgres) — no env vars needed outside local dev.

- **Empty DB?** Everything renders with clean empty states — fine for UI work.
- **Want live data?** Run the orchestrator (`minions plan demo --no-dry-run`, the cron jobs, etc.) against the same database and the meetings/roster/board come alive.

## Scripts

```bash
pnpm dev                 # dev server (Turbopack)
pnpm build               # production build
pnpm start               # serve the production build
pnpm lint                # eslint
pnpm exec tsc --noEmit   # typecheck (strict)
```

## Notes for contributors

- Data access lives in `lib/queries.ts` (server-side SQL via `@neondatabase/serverless`) and is validated with Zod schemas in `lib/schemas.ts`.
- Meeting rendering: `components/meetings/` — the 2D `RoundTable`, the `Meeting3D` island, and the shared `useMeetingFeed` hook that drives both 2D and 3D from one feed.
- Keep Three.js / R3F imports inside the dynamically-imported 3D island so they stay out of the shared bundle.

See the repo-root [`CONTRIBUTING.md`](../CONTRIBUTING.md) for the full workflow, and [`ARCHITECTURE.md`](../ARCHITECTURE.md) for how the console fits the larger system.
