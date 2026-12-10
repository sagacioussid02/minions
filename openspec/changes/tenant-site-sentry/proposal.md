# Tenant Site Sentry: deployment health and uptime on the tenant's own app

Epic: #262 · Builds on: `tenant-control-plane` (job queue, scheduler, worker) and the
org repo's `ops-site-sentry` / `post-deploy-verification` changes, whose
probe code this change reuses. First proof: the first customer's project,
which they publish with GitHub Pages. The first customer is a real user: the proof
observes their tenant and never changes their repo.

## Why

HQ's Sentry page is the clearest sign that this is a "living company":
someone watching your live app and telling you when it breaks. For a
tenant today it shows nothing, and the reason isn't missing machinery. The
machinery exists, but it only serves the founder:

| Piece | Exists | Why a tenant gets nothing |
|---|---|---|
| Uptime + TLS probes (`scheduled/site_sentry.py`) | yes, ran today | Writes every row under `MINIONS_FOUNDER_TENANT_ID`; runs from a GitHub Actions cron that this repo disables (`MINIONS_DISABLE_CRON`) |
| Post-merge checks (`post_deploy_verify.py`, `deployments/verifier.py`) | yes | Polls the Vercel API using the founder's token; tenants have no deploy config |
| Manifest fields (`deploy.production_url`, `deploy.health_checks`) | yes | Onboarding never fills them in; the customer's manifest has `deploy: null` |
| `site_health_samples` table + `/hq/sentry` page | yes, tenant-scoped reads | No tenant rows: the customer has 0 samples |
| Alerts to the owner | founder only | No tenant alert path |

So this change doesn't build a Sentry. It makes the existing one work for
tenants, safely, and proves it end to end on a real tenant app.

## What changes

- **The app URL comes from GitHub, not a text box.** The GitHub App
  subscribes to `deployment_status`. When a tenant repo deploys (GitHub
  Pages, Vercel, Netlify, or anything else that reports deployments), the
  successful event's `environment_url` becomes the project's production URL.
  A URL proven by the tenant's own repo is the only kind Sentry probes in
  v1. The owner can't type in an arbitrary URL for us to probe.
- **A new `site_sentry` job kind.** The scheduler keeps one next run per
  monitored tenant project, every 10 minutes. The worker runs the existing
  probe inside `tenant_scope`, writing under the tenant's own id.
- **Each deploy gets checked.** A `deployment_status: success` event
  queues an immediate `site_sentry` job tagged with the deploy's SHA, so
  "did the deploy break the site?" is answered within minutes. If a deploy
  from a crew-authored merge fails its checks, the owner is emailed and a
  draft revert PR is opened (never merged automatically), following the
  merge-freeze rule.
- **Probes are hardened before any tenant URL is fetched.** HTTPS only;
  private, loopback, link-local and metadata addresses refused after DNS
  resolution; at most 3 redirects, each re-checked; a 1 MB body cap; image
  scraping off for Sentry probes. This ships first and blocks everything else.
- **The owner is told when the state changes, never on every tick.**
  2 failures in a row open an alert and send one email. Recovery sends one
  "all clear". Failures in between are deduplicated.
- **HQ shows it.** `/hq/sentry` shows the tenant's checks, which already
  works once rows exist. The Home "Needs you" strip gets a site tile: down,
  certificate expiring, or the last deploy's checks failed.

## What stays

- The founder's Site Sentry cron and post-deploy verifier keep working
  unchanged until a later change moves the founder onto the job queue.
- Probe logic (`run_health_checks`, `_cert_expiry`) is reused, not
  rewritten. The hardening wraps the HTTP client it uses.
- No LLM calls. Sentry ticks cost a few HTTP requests and nothing on the
  Anthropic bill.

## Non-goals (v1)

- **Owner-typed URLs.** Deferred until ownership can be verified (for
  example a token served at a well-known path). Until then a tenant without
  a deploying repo sees "connect a deployment" instead of a URL field.
- **Browser or JS-rendered checks.** HTTP only, as in `ops-site-sentry`.
- **Security audits and credential rotation.** Next and last in the Sentry
  order. Rotation stays a reminder (the renewal radar already does this).
  Agents never handle secrets (`agents/safety.py`).
- **Paging, SMS, Slack.** Email via the existing notifier only.
- **Multi-region probing.**

## Acceptance (the proof run)

Steps 1, 2, 5 and 6 are observed on the first customer's project, as they
publish it, without touching their repo. Steps 3 and 4 break a site, so they
run on an operator-owned drill repo with Pages, never on a customer's.

1. A Pages deploy fires `deployment_status`. Within 10 minutes the project's
   production URL is `https://<owner>.github.io/<repo>/` and HQ
   shows it as the monitored URL, with "from GitHub Pages deployment" as
   its source.
2. `/hq/sentry` shows a green `GET /` check with latency and certificate
   expiry, under the customer's tenant only (the founder's page and other
   tenants' pages don't show it).
3. (Drill repo) A commit that breaks the page redeploys. Within 15 minutes
   the check is red, and the owner gets exactly one email and a Needs-you
   tile. A crew PR that breaks it also gets a draft revert PR.
4. (Drill repo) Restoring the page turns it green and sends exactly one
   "all clear".
5. Probing `http://169.254.169.254/`, `http://localhost`, a private
   address, or a URL that redirects to one is refused. Tests prove this, and
   no request leaves the worker.
6. Twelve hours of ticks add $0.00 to `cost_log`.
