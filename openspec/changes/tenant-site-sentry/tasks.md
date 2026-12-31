# Tasks: tenant Site Sentry

Rules (as in `tenant-control-plane`):

- One chunk = one branch = one **draft** PR off the latest `main`.
- Each PR passes pytest, `ruff check`, **`ruff format --check`**, mypy (no
  new errors), `tsc --noEmit`, eslint and `pnpm check:tenant-scoping`.
- No new secrets. Founder Sentry and post-deploy paths keep working.
- Contracts are in `design.md`. A contract problem goes on the epic issue.

## Order

```
Owner setup (O1, O2) ─────────────────────────────────────────────┐
Chunk 1 safe client ──┬── Chunk 3 job kind + worker ──┬── Chunk 5 alerts ──┬── Chunk 7 acceptance
Chunk 2 URL intake ───┴───────────────────────────────┴── Chunk 4 per-deploy ┘
                                                       Chunk 6 HQ ─────────┘
```

Chunk 1 blocks every chunk that fetches a tenant URL (3, 4, 5). Chunks 1, 2
and 6 can start at once.

---

## Setup (no code)

**Rule: a customer is never asked to change their repo for Sentry.** The customer
is a real user testing the product, not our sandbox. Sentry monitors whatever
their repo already deploys (today Pages renders their README: `GET /` is 200),
and every drill that breaks a site runs on a repo we own.

- [x] **O1: Pages on the customer's project.** Done by the customer (2026-12-09).
      Nothing more is asked of them: no `index.html`, no drill PRs.
- [x] **O2: Widen the GitHub App.** **Deployments: Read-only** is granted
      and accepted on the customer's installation: Sentry's discovery read
      their latest Pages deployment on 2026-12-10 03:48. To confirm in Chunk
      7: the **Deployment status** event subscription delivers.
- [ ] **O3: Our own drill repo.** An operator-owned repo with Pages and its
      own tenant, for the break-and-restore drill. Never a customer repo.

## Chunk 1: Safe HTTP client (D4)

Files: `src/minions/sentry/__init__.py`, `src/minions/sentry/safe_http.py`,
`tests/test_sentry_safe_http.py`.

- [ ] `safe_get(url, *, timeout=10, max_bytes=1_000_000, max_redirects=3) -> SafeResponse`
      (status, body prefix, latency_ms, final_url, error).
- [ ] HTTPS + port 443 only. Resolve, refuse any non-global address (the
      full list in D4, including IPv4-mapped IPv6), connect to the checked
      IP with SNI/Host = hostname.
- [ ] Manual redirects, each re-checked. Body cap, total timeout.
- [ ] `SafeResponse.cert_not_after` read from the pinned connection's peer
      certificate. Test: expiry is recorded with exactly one resolve and one
      connect per check.
- [ ] `run_health_checks(..., http=safe_get, scrape_images=False)` injection
      point. The founder path's defaults don't change.
- [ ] Tests: metadata IP, `localhost`, `10/8`, `172.16/12`, `192.168/16`,
      `100.64/10`, `::1`, `fc00::/7`, `::ffff:127.0.0.1`, redirect into a
      private address, rebinding (resolver returns public then private), 1 MB
      cap, timeout, `http://` refused, `:8443` refused. Network is mocked;
      no test opens a socket.

## Chunk 2: URL intake from deployments (D1, D2)

Files: `web/lib/deployment-webhook.ts`, `web/app/api/github-webhook/route.ts`
(the `deployment_status` branch only), `web/scripts/deployment-webhook-test.cjs`,
`src/minions/models/manifest.py` (two `DeployConfig` fields).

- [ ] `deploymentUpdateFromEvent(event)`: pure function. Accepts only
      `state=success`, a production environment, and an `https` URL.
      Returns `{installationId, repo, url, sha, deploymentId}` or null.
- [ ] `applyDeploymentUpdate(db, update)`: resolves tenant + project by
      installation and `source.repo`, then does one `jsonb_set` of
      `deploy.production_url`, `production_url_source='deployment'`,
      `production_url_seen_at`, `target='generic'`, filtered by `tenant_id`.
      *(The per-deploy job insert moved to Chunk 4: `jobs.kind` accepts
      `site_sentry` only after Chunk 3's migration.)*
- [ ] Founder Site Sentry and post-deploy verify skip tenant manifests, so
      a webhook-written tenant URL is never fetched by the plain client or
      filed under the founder.
- [ ] Unknown repo or installation: 200 and no writes.
- [ ] `DeployConfig.production_url_source`, `production_url_seen_at` (optional,
      default None, so old manifests still validate).
- [ ] Tests: Pages event → update; preview env ignored; `http://` ignored;
      `state=failure` ignored; foreign repo ignored; idempotent on replay.

## Chunk 3: `site_sentry` job kind + worker handler (D3)

Files: `src/minions/db/migrations/0030_site_sentry_jobs.sql` (renumber if
taken), `src/minions/jobs/models.py`, `src/minions/scheduled/scheduler.py`,
`src/minions/scheduled/site_sentry.py`, the worker handler registration in
`src/minions/__main__.py`.

- [x] Migration: widen the `jobs.kind` CHECK (`jobs_kind_check`). Additive
      only. *(`site_alert_state` moved to Chunk 5: it already exists in
      production with another shape.)*
- [ ] `JobKind.SITE_SENTRY`. Scheduler keeps one recurring job per monitored
      project (deployment-sourced URL only), every 10 min, coalescing missed
      ticks.
- [ ] `run_tenant_site_sentry(tenant_id, project, *, http)`: probes via
      Chunk 1, writes samples under `tenant_id` (not
      `MINIONS_FOUNDER_TENANT_ID`), runs the D1 backfill when the URL is
      missing, and returns an outcome string. Site failures are samples, not
      exceptions.
- [ ] Discovery mode (D3): one `{"mode": "discover"}` job per project with a
      repo and no deployment-sourced URL, every 6 h, plus one at onboarding.
      It reads the deployments API, sets the URL like the webhook does, and
      never probes.
- [ ] `max_attempts = 1` for this kind.
- [ ] Tests: samples carry the tenant id; down site → job succeeded; no URL →
      no recurring probe job but one discovery job; discovery finds a
      pre-permission Pages deploy and the next pass swaps in the probe job;
      founder `run_site_sentry` unchanged; scheduler is idempotent.

## Chunk 4: Check each deploy (D5, deploy part)

Files: `src/minions/scheduled/site_sentry.py` (per-deploy branch),
`src/minions/deployments/revert.py` (reuse only).

- [ ] Webhook: after `applyDeploymentUpdate`, insert the per-deploy
      `site_sentry` job (dedupe `site_sentry_deploy:{tenant}:{project}:{sha}`,
      `run_at = now + 60 s`), moved here from Chunk 2.
- [ ] A job with `payload.sha` probes up to 3 times, 60 s apart, in one run.
- [ ] All 3 fail: one `deploy_check_failed` activity row and one email naming
      the SHA. If the SHA is the merge of a crew-authored PR, open a **draft**
      revert PR through `revert.py` and link it. Never merge.
- [ ] Tests: human deploy → email, no revert; crew deploy → draft revert;
      pass on the second probe → nothing sent.

## Chunk 5: Alert state + owner email (D5)

- [x] Migration `0031_site_alerts.sql`: a new `site_alerts` table keyed
      `(tenant_id, project)`, RLS forced. *(Not `site_alert_state`: its
      production key has no tenant; see D5.)*

Files: `src/minions/sentry/alerts.py`, `tests/test_sentry_alerts.py`,
renderer cases in `web/lib/activity-renderer.ts`.

- [ ] State machine: open at 2 failures, close at 2 successes, 30-min reopen
      grace, one email per transition, rows in `site_alerts`.
- [ ] Same notifier and recipient as the sprint-proposal email. A notifier
      error → `notification_failed` row, job still succeeds.
- [ ] Activity events `site_down`, `site_recovered`, `deploy_check_failed`
      rendered as sentences.
- [ ] Tests: 12 failing ticks → 1 email; recovery → 1 all-clear; flapping
      within the grace window → no immediate email; reopened and still down
      30 min later → one "down again" email; notifier raises → job ok.

## Chunk 6: HQ (D6)

Files: `web/app/hq/sentry/page.tsx`, `web/components/sentry/*`,
`web/components/home/NeedsYouStrip.tsx`, `web/lib/needs-you.ts`,
`web/scripts/sentry-tenant-test.cjs`.

- [ ] Sentry page: monitored URL + source + seen-at. Empty states for "App
      permission missing" and "No deployment yet".
- [ ] Needs-you site tile, worst state first (D6), linking to `/hq/sentry`.
- [ ] Every query filters by `tenant_id`. `check:tenant-scoping` passes.
- [ ] Tests: tile ordering; empty states; tenant A never sees tenant B's
      samples.

## Chunk 7: Acceptance

- [ ] **On the first customer, read-only.** Observe proposal § Acceptance steps 1, 2,
      5 and 6 from their tenant's rows and HQ: the URL from the deployment,
      green checks under their tenant only, no request to a refused address,
      $0 in `cost_log`. Touch nothing in their repo or settings. Record the
      evidence (timestamps, sample rows, `cost_log` query) in the epic.
- [ ] **On our drill repo (O3).** Steps 3 and 4: a commit that breaks the
      page (human deploy: one email, no revert), a crew PR that breaks it
      (one email plus a draft revert), then restore (one "back up").
- [ ] Note anything that needed a manual step and file it.
