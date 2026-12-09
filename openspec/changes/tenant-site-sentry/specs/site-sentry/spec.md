# Site Sentry (tenant): spec delta

## ADDED Requirements

### Requirement: The production URL comes from the tenant's own deployments
A tenant project's monitored URL SHALL be set only from a successful
production `deployment_status` event (or the D1 backfill read) for that
project's own repository, received through the signed GitHub App webhook.

#### Scenario: GitHub Pages deploy sets the URL
- **WHEN** `minionsy/hello-minions` reports `deployment_status` `success` in environment `github-pages` with `environment_url` `https://minionsy.github.io/hello-minions/`
- **THEN** the minionsy `hello-minions` manifest has `deploy.production_url` set to that URL and `deploy.production_url_source` = `deployment`
- **AND** a `site_sentry` job for that deploy's SHA is queued

#### Scenario: Another installation's repository
- **WHEN** a `deployment_status` arrives for a repository that no project of the installation's tenant tracks
- **THEN** no manifest changes and no job is queued

#### Scenario: Preview and non-HTTPS deploys are ignored
- **WHEN** the event is for a non-production environment, or its `environment_url` is not `https://`
- **THEN** no manifest changes

#### Scenario: Missed webhook
- **WHEN** a project had a successful Pages deploy before the App had the Deployments permission
- **THEN** a discovery `site_sentry` job exists for the project even though it has no URL
- **AND** that job reads the latest successful production deployment and sets the URL, without probing
- **AND** the next scheduler pass replaces it with the recurring 10-minute probe job

#### Scenario: Repo that never deploys
- **WHEN** a tenant project has never had a production deployment
- **THEN** its discovery job runs at most every 6 hours and no probe job exists

### Requirement: Probes cannot reach internal addresses
Every Sentry HTTP request SHALL go through the safe client. It SHALL refuse
non-HTTPS URLs, non-443 ports, and any host that resolves to a non-global
address, including after each redirect.

#### Scenario: Metadata endpoint
- **WHEN** a probe target is `https://169.254.169.254/` or resolves to it
- **THEN** no connection is opened and the sample records "refused: non-public address"

#### Scenario: Redirect into a private network
- **WHEN** a public URL redirects to `https://10.0.0.5/`
- **THEN** the redirect is not followed and the sample fails with the refusal

#### Scenario: DNS rebinding
- **WHEN** a host resolves to a public address at check time
- **THEN** the connection goes to that checked address, not to a fresh lookup

#### Scenario: Certificate expiry uses the checked connection
- **WHEN** a probe records certificate expiry
- **THEN** the expiry is read from the TLS handshake of the connection made to the checked address
- **AND** no second DNS lookup or connection is made for it

#### Scenario: Large or slow responses
- **WHEN** a response body is larger than 1 MB or takes longer than 10 s
- **THEN** reading stops and the sample records the limit that was hit

### Requirement: Scheduled ticks per monitored project
The scheduler SHALL keep exactly one next `site_sentry` job for each tenant
project with a deployment-sourced production URL, due every 10 minutes, and
the worker SHALL run it inside that tenant's `tenant_scope`.

#### Scenario: Samples land under the tenant
- **WHEN** a `site_sentry` job for minionsy runs
- **THEN** every `site_health_samples` row it writes has minionsy's `tenant_id`
- **AND** none has the founder's

#### Scenario: A down site does not kill the job
- **WHEN** every check fails
- **THEN** the job ends `succeeded` with outcome like "1 check failing" and the failures are samples

#### Scenario: Unmonitored project
- **WHEN** a tenant project has no deployment-sourced URL
- **THEN** no recurring `site_sentry` job exists for it

### Requirement: One email per state change
The owner SHALL get one email when a check is failing (2 in a row) and one
when it recovers (2 in a row). There SHALL be no email for other ticks.

#### Scenario: Sustained outage
- **WHEN** `GET /` fails on 12 consecutive ticks
- **THEN** exactly one "site down" email is sent

#### Scenario: Recovery
- **WHEN** the failing check then succeeds twice
- **THEN** exactly one "all clear" email is sent and the Needs-you tile returns to "Site up"

#### Scenario: Flapping, then down for good
- **WHEN** a check recovers ("all clear" sent), fails again 10 min later, and stays down
- **THEN** no email is sent at the re-failure
- **AND** exactly one "down again" email is sent 30 min after the alert reopened

#### Scenario: Notifier down
- **WHEN** sending the email raises
- **THEN** the job still succeeds and a `notification_failed` activity row is written

### Requirement: Each deploy is checked
A successful production deploy SHALL be probed within 2 minutes. A deploy
whose checks fail SHALL be reported once, naming its SHA.

#### Scenario: Broken deploy by a person
- **WHEN** a human-authored commit deploys and all 3 in-job probes fail
- **THEN** the owner gets one "latest deploy broke the site" email naming the SHA
- **AND** no revert PR is opened

#### Scenario: Broken deploy from a crew PR
- **WHEN** the deployed SHA is the merge of a crew-authored PR and all 3 probes fail
- **THEN** a draft revert PR is opened and the email links it
- **AND** the revert PR is never merged automatically

### Requirement: Sentry costs no LLM spend
Sentry jobs SHALL make no LLM calls.

#### Scenario: A day of ticks
- **WHEN** a project is monitored for 24 hours
- **THEN** `cost_log` has no rows attributed to Sentry
