# Design: self-healing ops

## Architecture

```
dispatcher tick (every 5 min, this repo)
  worker drains jobs ─► incident sweep (SQL, no LLM)                      D1
                            │ signature + redaction                       D2
                            ▼
                        incidents (private, Postgres)                     D3
                            │ new / regression ─► operator email
                            ├──► redacted issue in the product repo        D4
                            └──► tenant HQ note (affected tenants only)    D8
founder org (org repo crons)
  on-call diagnosis crew ─► redacted diagnosis comment                    D5
  issue work queue ─► engineer crew ─► draft fix PR + regression test     D6
  operator merges ─► sweep sees the signal clear ─► resolved ─► lesson    D7
```

Detection lives where the jobs run (the dispatcher). Diagnosis and fixing
live with the founder org, because the platform is the founder's project.

## D1: Signals

The sweep runs at the end of each `minions worker --once`, outside any
tenant scope. It reads only `jobs` (and `tenant_projects` for cadence). Three
signals, each with a fixed threshold:

| Signal | Fires when | Severity |
|---|---|---|
| **Repeating failure** | One `(tenant, project, kind)` has 3 failed attempts in a row (`job_retrying` or `dead`) with the same signature, or 3 dead jobs in 24 h | `high` if the kind is `pr_sync`, `execute_approved` or `weekly_planning`; else `medium` |
| **Stalled ritual** | A project's `scrum` or `weekly_planning` has not succeeded within 2x its cadence while jobs for it keep running (so it's not just paused) | `medium` |
| **Spreading failure** | The same signature in 2 or more tenants within 1 h | `critical` |

A clean success for the same `(tenant, project, kind)` resets that series.
Benign outcomes (`skipped: proposal pending`, `skipped: already planned`,
`skipped: Sprint N still in flight`) are successes. A handler that hits a
real fault must raise, as #270 made Site Sentry do. That keeps the signal
honest without parsing outcome text.

## D1b: Watching the watcher

The sweep runs inside the dispatcher, so a dead dispatcher (a disabled
schedule, broken secrets, a crash before the sweep) would silence it too:
the exact silence this change exists to end. Two checks, neither run by the
dispatcher:

- **Heartbeat row.** Every sweep upserts `ops_heartbeats(component =
  'incident_sweep', last_run_at, last_ok_at, last_error)`. A sweep that
  raises still writes `last_run_at` and the error.
- **Watchdog (hourly, plus a daily backstop).** `python -m
  minions.incidents.watchdog` reads that row and the `jobs` table. It runs from
  two places, neither of them the dispatcher:
  - hourly from a standalone workflow in the product repo (`ops_watchdog.yml`).
    It doesn't use `_cron-shared.yml` and ignores `MINIONS_DISABLE_CRON`.
    Public-repo minutes are free.
  - daily from the founder org repo, for the case the hourly one can't see:
    the product repo's Actions stopping altogether (disabled, or the 60-day
    inactivity rule for public repos). That's about 30 private minutes a month;
    an hourly private cron would be about 720, and the org has been cutting its
    crons for minutes.

  Each installs only the check (psycopg, pydantic, pyyaml; about 6 s).
  It emails the operator when:
  - the sweep hasn't run OK for 30 min (6 ticks);
  - or any job has been due and unclaimed for 30 min (the dispatcher isn't
    draining).

  It sends one email when the outage starts and one when it ends. The open
  outage is kept on the watchdog's own `ops_heartbeats` row, keyed by its start
  time and saved only after the email goes out, so a failed send is retried.
  Both schedules share that row, so whichever notices first sends the only
  email. It writes no incident (the incident machinery is what's down). If it
  can't email (no operator address or app password), it exits non-zero
  instead of recording an outage nobody heard about.
- **Operator address.** `MINIONS_OWNER_EMAIL` overrides `portfolio.yaml`'s
  `owner`, and a placeholder owner (`example.com`) is refused. The product
  repo's portfolio owner is a placeholder, so it needs the secret; the org
  repo passes its own portfolio owner.
- **`/admin/incidents`** (founder only, like the other `/admin` pages) shows
  the sweep's and the watchdog's last runs, red past their thresholds, and
  the due jobs nobody has claimed. The page is served by the web app, so it
  needs no Actions run to show it.

Worst case: the dispatcher dies and the operator hears within about 90
minutes (30-minute threshold plus the hourly check). If the product repo's
Actions stop altogether, the daily backstop reports it within about a day.
Both repos' schedules failing together is the residual risk; the admin page
still shows it.

## D2: Signature and redaction

`signature(error) -> (text, hash)`. The text is the error with identifiers
replaced:

- UUIDs → `<uuid>`; 7–40 hex → `<sha>`; numbers → `<n>`;
- quoted strings `'…'` / `"…"` → `<name>`; URLs → `<url>`; emails → `<email>`;
- paths under a checkout → their repo-relative path.

`hash = sha256(kind + ":" + text)[:12]`. #269's three errors become two
signatures: `manifest not found for project <name> under tenant <uuid> (…)`
for pr_sync and `project <name> not found in tenant manifests` for scrum. The
sweep links signatures that start within 30 min of each other in the same
tenant into one incident, so #269 is one incident.

`redact(text, known)` is the same substitution, applied to anything that
leaves the database. **As built (#276)** it runs a first layer: `known` holds
the affected tenants' identifiers (project slug and name, repo, site URL,
owner email, read from `tenant_projects`). Each is replaced wherever it
appears, quoted or not. Patterns alone can't tell an unquoted slug from a
word; the sweep knows exactly which identifiers to look for. A test runs made-up identifiers of every shape we store through it (tenant
id, project, repo, site URL, owner email) and asserts none survive.

## D3: `incidents` table

```sql
incidents (
  id            uuid primary key,
  signature     text not null,        -- hash; one open incident per signature
  summary       text not null,        -- redacted signature text
  severity      text not null,        -- medium | high | critical
  status        text not null,        -- open | diagnosing | fix_proposed | resolved
  regression    boolean not null default false,
  first_seen    timestamptz not null,
  last_seen     timestamptz not null,
  occurrences   int not null,
  issue_number  int,
  fix_pr        text,
  lesson_id     uuid,
  resolved_at   timestamptz,
  resolution    text                  -- fixed | stopped_occurring
)
incident_impacts (incident_id, tenant_id, project, kind, job_ids uuid[],
                  sample_error text,  -- raw, private
                  first_seen, last_seen)
```

- Unique partial index on `signature` where `status <> 'resolved'`.
- `incidents` holds no customer data and has no tenant RLS. The web reads it
  only on operator pages.
- `incident_impacts` is tenant data: forced RLS with the standard
  `tenant_isolation` policy, on `check:tenant-scoping`'s list. A tenant's HQ
  sees only its own impacts.
- Store per the 3-file pattern (`store.py`, `store_postgres.py`,
  `store_factory.py`).

**Resolution.** An incident resolves when its signal has been clear for 24 h:
`fixed` if its fix PR merged, else `stopped_occurring` (which still notes "no
fix merged" on the issue). A resolved signature that fires again reopens the
same row with `regression = true`:

- after `fixed`: severity `critical`, and the email names the fix that didn't
  hold;
- after `stopped_occurring`: severity `high`, and the email says it "came
  back; no fix was ever merged". It doesn't claim a fix regressed.

## D4: The public issue

Filed in the product repo by the dispatcher's worker
(`--incident-repo ${{ github.repository }}`), using the worker's existing
`GITHUB_TOKEN`, so the workflow needs no new permissions. Title:
`Incident: <kind> failing (<summary>)`. Labels: `incident`, `minions:incident`,
`severity:<level>`, created if missing. A hidden marker in the body lets a
sweep that crashed after filing find the issue instead of filing twice, and
publishing runs under the sweep's advisory lock.

The body is built only from `incidents` (never `incident_impacts`): incident
id, job kind, redacted signature, first/last seen, occurrences, number of
affected tenants (not who), and the code location from the traceback when
there is one (job errors don't keep tracebacks yet, so not in v1). Later
changes are rate-limited comments (at most one an hour) for new tenants,
severity changes, resolution and regression; the issue closes on resolution
and reopens on a regression. An incident that resolves before it was ever
filed files nothing.

An issue never contains a tenant id, project name, repo, URL, email or raw
error. If redaction can't produce a body (an unknown shape), the issue says
"details in incident `<id>`" and nothing else.

## D5: Diagnosis (on-call crew)

The founder org adds an on-call crew (Principal tier) that takes
`minions:incident` issues in order of severity. Its inputs:

- the private record, `incidents` and `incident_impacts`, including raw errors;
- a checkout of the product repo at `main`;
- the merges in `[first_seen − 24 h, first_seen]`, with their diffs;
- the code at the traceback location.

Its output is one comment on the issue:

- the suspected merge;
- the cause in two or three sentences;
- a proposed fix and the test that would catch it.

The crew writes from private evidence, so its prose is not trusted to be
clean. **The comment is posted only through `redact_or_none`**, the same
gate as the issue body. When that returns None, the issue gets only
"Diagnosis ready in incident `<id>`" and the full text stays in the private
record and the operator email. A fixture test feeds a diagnosis that quotes
customer identifiers through the gate.

Where it can, it first writes that test and runs it to show it fails on
`main`. It never runs anything against a customer's repo or site.

It may also conclude "needs a human", with a reason. The incident then stays
`open` and the operator email says so.

Budget: $2 per incident, $10 a day, both configurable. Past the cap, the
issue is labelled `needs-human` and nothing more is spent.

## D6: Fix through the normal gate

- The product repo is onboarded to the founder org as
  `projects/minions-platform.yaml`, with the GitHub-issues work queue.
- Policy for it:
  - every PR is a **draft**, risk `high`;
  - `auto_merge: false`;
  - `never_auto_approve` covers `agents/safety.py`, `github/client.py`,
    `approval/**`, `db/migrations/**`, `merge_freeze/**` and
    `incidents/redaction.py`.
- The diagnosis comment becomes the engineer crew's brief. Preflight runs the
  repo's own tests. **The PR must add a test that fails on `main` and passes
  on the branch**; preflight checks this by running the new test on both
  trees. A PR without one doesn't open.
- The PR says `Fixes #<issue>`, and the incident moves to `fix_proposed`. The
  operator approves and merges; nothing auto-merges.

## D7: Learning

On `resolved/fixed`, the org writes one `AgentLearningRecord`:

- `kind = "risk"`, `confidence = "high"`;
- the fact: signature, cause, fix PR, and the guard that would have caught it.

For #269 that guard reads: "Values a SQL writer stores into a manifest must
round-trip through the model in a test." The record is scoped to the
platform project and to the roles that touched the cause (engineer, the
principal on review), so planning and review see it through the existing
`list_relevant`.

A regression after a fix links back to the earlier lesson, and the email
names it: "this came back after the fix in #270". A recurrence after
`stopped_occurring` has no fix or lesson to name, and its email says so.

## D8: What people see

- **The affected tenant's HQ:** a Needs-you note while an impact on its
  projects is open, in plain words: what isn't working, since when, and "we're
  on it". After an hour without failures (the incident stays open for 24 h)
  it says "no failures since"; after resolution it reads "fixed" for 24 h. There are no incident
  ids, internals or other tenants.
- **Operator:**
  - one email per new or regressed incident, with the redacted summary, the
    affected tenants (private, in the email only) and the issue link;
  - an `/admin/incidents` list.
- **Activity:** `incident_opened`, `incident_resolved` and
  `incident_regressed` in the operator feed only.

## Testing strategy

- Pure tests for signature, redaction and each signal's threshold, using
  #269's job rows as fixtures with made-up identifiers of the same shapes.
- A store test against both backends.
- A sweep test that is idempotent: re-running a tick changes nothing.
- An issue-body test that greps for every identifier in the fixtures.
- Acceptance: replay #269 (proposal § Success).

## Known risks

- **Noisy signatures:** two different bugs share a signature, or one bug
  makes many. Mitigation: the 30-minute linking window, and the operator can
  merge or split incidents from `/admin/incidents`.
- **Redaction misses a new identifier shape.** Mitigation: the issue is built
  from redacted fields only, the unknown-shape fallback, and the fixture test.
- **The diagnosis is wrong.** It's a comment and a draft PR; the operator's
  merge is the gate. The cost cap bounds a confused crew.
- **An agent editing its own platform.** Mitigated by the never-auto-approve
  paths, draft-only, no auto-merge, and the unchanged safety rules.
