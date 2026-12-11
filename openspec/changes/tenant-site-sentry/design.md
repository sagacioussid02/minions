# Design: tenant Site Sentry

Fixed contracts for every chunk in `tasks.md`. If one is wrong, stop and
raise it on the epic issue instead of diverging.

## Flow

```
 tenant repo deploys (Pages / Vercel / …)
        │ deployment_status (GitHub App webhook, signed)
        ▼
 web /api/github-webhook ──► resolve installation → tenant + project   (D1)
        │                    store production_url (source=deployment)    (D2)
        │                    enqueue site_sentry job {sha}               (D3)
        ▼
 jobs ◄── scheduler: one next site_sentry per monitored project / 10 min (D3)
        │
 worker (tenant_scope) ──► safe probe (D4) ──► site_health_samples
        │                                     site_alerts ──► owner email (D5)
        ▼
 HQ: /hq/sentry · Needs-you site tile                                     (D6)
```

The web never fetches a tenant URL. It only records the URL and queues a
job. Every probe runs in the worker, behind D4.

## D1: Where the URL comes from

- The GitHub App adds the **Deployments: read** permission and subscribes
  to the **`deployment_status`** event. Existing installations must accept
  the new permission (GitHub emails the account owner). Until they do,
  nothing changes for them. HQ says "approve the Deployments permission
  to turn on Sentry" with a link to the installation settings.
- On `deployment_status` with `state == "success"` and an `environment_url`:
  - Resolve `installation.id` to the tenant (`tenant_github_installations`)
    and `repository.full_name` to the tenant project whose
    `manifest_json.source.repo` matches. No match: ignore (200, no write).
  - Accept only `https://` URLs. Store them per D2.
  - Production environments only: `environment` in {`github-pages`,
    `production`, `Production`} or `production_environment == true`.
    Preview deploys are ignored in v1.
- GitHub Pages: both "Deploy from a branch" (the built-in
  `pages-build-deployment` workflow) and Actions-based Pages create a
  deployment in the `github-pages` environment, so the same handler covers
  both.
- **Backfill for installs that already deployed:** the D3 discovery job
  reads the latest successful production deployment status through the
  installation token (`GET /repos/{o}/{r}/deployments?environment=…`, then
  `/statuses`) and applies it exactly as the webhook would. The first customer's project is
  this case: it deployed to Pages before the App had the permission.

## D2: Manifest fields

Reuse `deploy.production_url` and `deploy.health_checks`. Add one field:

```python
class DeployConfig(BaseModel):
    ...
    production_url_source: Literal["manual", "deployment"] | None = None
    production_url_seen_at: datetime | None = None   # last deployment_status that set it
```

- Tenant writes always set `production_url_source = "deployment"`. Sentry
  probes a tenant project only when the source is `"deployment"`
  (`"manual"` is the founder's YAML, unchanged).
- `health_checks` defaults to `[GET /]` when empty, as the verifier already
  does. Editing checks in HQ is a later change.
- `deploy.target = "generic"` for tenant projects: no Vercel API polling,
  because the deployment event itself says the deploy finished.
- Written by the web (webhook) with a single `jsonb_set` on
  `tenant_projects.manifest_json`, filtered by `tenant_id`, so other
  manifest fields can't be clobbered.

## D3: Job kind and scheduling

- `JobKind.SITE_SENTRY = "site_sentry"`, project-scoped. New migration (the
  next free number, `0030` at the time of writing) widens the `jobs.kind`
  CHECK to include it. Additive only.
- **Recurring:** `materialize_jobs` keeps one next `site_sentry` job per
  tenant project that has a deployment-sourced `production_url`, with
  dedupe key `site_sentry:{tenant}:{project}`, `run_at = max(last finished +
  10 min, now)`. Missed ticks coalesce into one (A10).
- **As built (#267): one job per project, not two modes.** The same
  `site_sentry` job looks for a deployment when the project has no URL and
  probes when it has one. It's due every 6 h without a URL and every 10 min
  with one, and finding a URL pulls the pending run forward. The trigger is
  the same and there's one dedupe key. The paragraph below is the original
  two-mode description.
- **Discovery (projects with no URL yet):** `materialize_jobs` keeps one
  `site_sentry` job with `payload = {"mode": "discover"}` for each tenant
  project that has a GitHub repo but no deployment-sourced URL, dedupe key
  `site_sentry_discover:{tenant}:{project}`, due every **6 hours**, plus a
  first run as soon as the project is onboarded or the App installation gains
  the Deployments permission. It only reads the deployments API (D1
  backfill). It never probes. Once it sets a URL, the next `materialize_jobs`
  replaces it with the recurring probe job. Without this, a project whose
  deploy predates the webhook would never get a job, because recurring
  ticks only exist for projects that already have a URL.
- **Per deploy:** the webhook inserts a job with dedupe key
  `site_sentry_deploy:{tenant}:{project}:{sha}`, `run_at = now + 60 s` (Pages
  CDN propagation), `payload = {sha, deployment_id, environment_url}`.
  These don't replace the recurring job.
- `max_attempts = 1`. A failed probe is a sample, not a job failure. The job
  only fails on infrastructure errors (DB down). A dead Sentry job must
  never page the owner about their site.
- **Worker load:** ~144 ticks per project per day, each a few HTTP requests
  with a 10 s timeout per check and at most 5 checks per project. The
  5-minute dispatcher already runs. Public-repo Actions minutes are free.

## D4: Safe probing (blocks everything else)

A `sentry/safe_http.py` client that every Sentry fetch goes through.
`run_health_checks` gets it injected, and the founder path keeps its
current client until it moves too.

- Scheme `https` only. Port 443 only (v1).
- Resolve the host and refuse unless every address is globally routable:
  reject private, loopback, link-local (incl. `169.254.169.254`),
  multicast, reserved, CGNAT `100.64/10`, IPv6 ULA and site-local, and
  IPv4-mapped forms of all of these. Connect to the checked IP with SNI or
  Host set to the hostname, so DNS can't be swapped between check and
  connect (no DNS rebinding).
- Redirects followed manually, at most 3, each target re-checked by the
  same rules.
- Read at most 1 MB of the body. 10 s total timeout per check.
- No cookies, no auth headers. A fixed `User-Agent: minions-sentry/1`
  identifies us to site owners.
- Image scraping (`_extract_image_urls`) is off for Sentry probes.
- **Certificate expiry comes from the probe's own pinned connection**: the
  peer certificate's `notAfter` from the handshake `safe_get` already made.
  `_cert_expiry(hostname)` opens its own connection after a separate DNS
  lookup, so it bypasses these checks and is not used on the tenant path.
- Errors are recorded as sample text, redacted the same way as job errors.

## D5: Alert state and the owner email

- **As built (#272):** alert state lives in a new table, `site_alerts`,
  keyed `(tenant_id, project)`: `state`, `consecutive_failures`,
  `consecutive_successes`, `opened_at`, `notified_open`, `cleared_at`,
  `last_notified_at`, with forced RLS. The production `site_alert_state`
  (org repo, the founder's Sentry) has `PRIMARY KEY (project, check_path)`
  with no tenant in the key, so two tenants with a project of the same name
  would collide. Changing that key would break the founder cron's
  `ON CONFLICT`, so it is left untouched. The state is per project: a tick
  is OK when every check passes.
- Open an alert after **2** consecutive failures; send one email. Close it
  after **2** consecutive successes; send one "all clear". No other emails
  while it's open.
- **Flapping grace:** a re-failure within 30 min of an "all clear" reopens
  the alert without an immediate email, so a flapping site doesn't send a
  pair of emails every few ticks. This defers the email; it never drops it.
  If the reopened alert is still open 30 min later, one "down again" email
  goes out. A site that stays down is never left silent.
- **Deploy check failure:** a per-deploy job probes up to **3 times, 60 s
  apart, within the one job run**. The worker never queues follow-ups
  (control-plane A3), so there are no extra jobs and no attempts spent. If
  all 3 fail, it sends one "your latest deploy broke the site" email naming
  the SHA. If
  that SHA is a merge of a crew-authored PR, it also opens a **draft** revert
  PR through the existing revert helper and never merges it. A
  human-authored deploy gets the email only.
- Email goes through the same notifier and recipient as the sprint-proposal
  email (`weekly_planning`, #226). A notifier failure writes a
  `notification_failed` activity row and never fails the job.
- Activity rows: `site_down`, `site_recovered`, `deploy_check_failed`, all
  rendered in human terms (no event names in the UI, as in #244).

## D6: HQ

- `/hq/sentry` already reads `site_health_samples` by tenant. Add: the
  monitored URL and its source ("from GitHub Pages deployment, 2 h ago"),
  and an empty state with one action: "Turn on Sentry: approve the
  Deployments permission" or "No deployment seen yet: publish the repo
  (GitHub Pages works)".
- Needs-you strip: a site tile, worst state first: `Site down since 14:02`
  › `Last deploy failed its checks (abc1234)` › `Certificate expires in 6
  days` › `Site up · 120 ms`. It links to `/hq/sentry`.
- Every query filters by `tenant_id` (the `check:tenant-scoping` tripwire
  already lists `site_health_samples`).

## Open questions (recommendations filled in)

1. **Tick cadence:** every 10 min, the same as the founder. *Recommended.*
2. **Alert thresholds:** open after 2 failures, close after 2 successes,
   30-min reopen grace. *Recommended.*
3. **Owner-typed URLs:** not in v1 (D1). *Recommended.* Revisit once a
   well-known-path ownership check exists.
4. **Preview deploys:** ignored in v1. *Recommended.*
5. **Draft revert on a crew deploy failure:** in v1, draft only.
   *Recommended*, because it matches merge-freeze and keeps the human in
   the loop.
