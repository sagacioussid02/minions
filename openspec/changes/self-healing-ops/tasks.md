# Tasks: self-healing ops

Rules:

- One chunk = one branch = one **draft** PR off the latest `main` (the
  product repo unless a chunk says org repo).
- Each PR passes pytest, `ruff check`, `ruff format --check`, mypy (no new
  errors), `tsc --noEmit`, eslint and `pnpm check:tenant-scoping`.
- **No customer data in this public repo**: not in fixtures, specs, issues,
  PR text or commit messages. Tests use made-up identifiers with the same
  shapes as #269's (a uuid, a slug, an `https://<owner>.github.io/<repo>/` URL).
- Contracts are in `design.md`. A contract problem goes on the epic issue.

## Order

```
Chunk 1 signature + redaction ──┬── Chunk 2 incidents store + sweep ──┬── Chunk 3 public issue
                                │                                     ├── Chunk 7 HQ note + ops list
                                │                                     └── Chunk 4 platform project (org repo)
                                │                                              └── Chunk 5 diagnosis crew
                                │                                                     └── Chunk 6 tested fix + lesson
                                └──────────────────────────────────────────────────────── Chunk 8 acceptance
```

**Stage 1 (before the Dec 15 beta):** chunks 1, 2, 2b, 3, 7. Notice and tell;
no LLM, no agent edits the platform.

**Stage 2:** chunks 4, 5, 6. Originally gated on the beta; pulled ahead of
the Dec 15 launch and built in the product repo (#281, #282, 6b). Chunk 8 runs the Stage 1 half of
the acceptance before the beta, and the rest after Stage 2.

---

## Chunk 1: Signature and redaction (D2)

Files: `src/minions/incidents/signature.py`, `src/minions/incidents/redaction.py`,
`tests/test_incident_signature.py`.

- [ ] `signature(kind, error) -> Signature(text, hash)` per D2.
- [ ] `redact(text)` with the same substitutions; `redact_or_none` returns
      None when a token looks like an identifier it can't classify.
- [ ] Fixtures: #269's three errors (identifiers replaced) → two signatures; a made-up
      tenant id, project, repo, site URL and owner email never survive `redact`.

## Chunk 2: Incidents store and sweep (D1, D3)

Files: migration `00NN_incidents.sql`, `src/minions/incidents/{store,store_postgres,store_factory,sweep}.py`,
the hook at the end of `minions worker --once`, `tests/test_incident_sweep.py`.

- [ ] `incidents` (no tenant data) and `incident_impacts` (forced tenant RLS,
      added to `check:tenant-scoping`).
- [ ] Sweep: the three signals with their thresholds, 30-minute linking,
      benign skips as successes, idempotent.
- [ ] Resolution after 24 h clear (`fixed` / `stopped_occurring`);
      regression reopen.
- [ ] Operator email per new or regressed incident (founder notifier).
- [ ] Activity: `incident_opened`, `incident_resolved`, `incident_regressed`
      (operator feed only).
- [ ] Tests: #269 replay opens one `high` incident and one email; re-run
      changes nothing; benign skips open nothing; two tenants → `critical`.

## Chunk 2b: Watching the watcher (D1b) — Stage 1

Files: migration `0033_ops_heartbeats.sql`, the sweep's heartbeat write,
`incidents/watchdog.py`, `.github/workflows/ops_watchdog.yml` (hourly),
`/admin/incidents`, and (org repo) a daily backstop workflow. Landed in #277
(re-landed in #278 after #277 merged first) and minions-org#142.

- [x] Every sweep upserts its heartbeat, including on failure.
- [x] Watchdog: sweep not OK for 30 min, or a job due and unclaimed for
      30 min → one operator email at the start and one at the end of the
      outage, deduped by start time.
- [x] `/admin/incidents` shows the last sweep time, red past 30 min.
- [x] `MINIONS_OWNER_EMAIL` overrides a placeholder portfolio owner, so operator
      emails from the product repo actually send.
- [x] Tests: stale heartbeat → one email; still stale an hour later → no
      second email; recovered → one email; fresh heartbeat → nothing.

## Chunk 3: Redacted public issue (D4)

Files: `src/minions/incidents/issue.py`, `.github/workflows/dispatcher.yml`
(`--incident-repo`), migration `0034_incident_issues.sql`,
`tests/test_incident_issue.py`. Landed in #279.

- [x] File one issue per incident from `incidents` fields only; labels
      `incident`, `minions:incident`, severity.
- [x] Rate-limited comments (1/h) for new impacts, severity, resolution;
      close on resolution, reopen on regression.
- [x] Unknown-shape fallback body.
- [x] Test: the body and every comment contain none of the fixture
      identifiers.
- [ ] Code location from the traceback: waits on job errors keeping one.

## Chunk 4: The platform as a founder project (D6) — folded into 6b

Built in the product repo instead of as an org-repo manifest: the platform's
manifest is constructed in code (`incidents/fix.py: platform_manifest`), so no
cron loads it, nothing plans for it, and the PR review loop never sees its PRs
(no auto-merge). The issue work queue isn't used: a fix starts from a finished
diagnosis, not from a claimed issue.

- [x] Risk `high`, draft PRs only, the operator merges every one.
- [x] Protected paths an automated fix never touches: `agents/safety.py`,
      `github/client.py`, `approval/**`, `db/migrations/**`,
      `merge_freeze/**`, `incidents/redaction.py`, `.github/**`. A diagnosis
      naming one is not proposed; output touching one opens no PR.
- [x] A fix runs only after a diagnosis (the diagnosis comment precedes it).

## Chunk 5: On-call diagnosis crew (D5) — Stage 2

Built in the product repo, not the org repo, on the incident store, redaction
gate and issue publisher already there (#281).

- [x] Crew (Principal tier) with inputs per D5; merge-window lookup. (The
      optional failing test on `main` moves to 6b.)
- [x] One comment, posted only through `redact_or_none` (None → "Diagnosis
      ready in incident `<id>`"); fixture test with a diagnosis quoting
      identifiers; `needs-human` path; $2/incident, $10/day caps
      with cost attribution to the platform project.
- [x] Tests: #269 fixtures → the suspected change is a merge that writes
      `production_url_seen_at`; cap reached → `needs-human`, no further spend.

## Chunk 6: Tested fix and lesson (D6, D7) — Stage 2

- [x] 6b: a `done` diagnosis becomes a high-risk `bug` Decision for
      `minions-platform` (operator approval); once approved the engineer
      (Sonnet tier) writes the fix and one test from the diagnosis and the
      full text of the files it names, never from raw sample errors. Output
      naming a known customer identifier is refused.
- [x] Preflight requirement: in a scratch copy of `main` (secrets stripped,
      network cut where the runner allows), the new test fails with only the
      test applied and passes with the fix; otherwise no PR. One retry with
      the failure; $3/fix, $10/day caps. Draft PR says `Fixes #N`.
      `worker --fix-incidents`; state in `incident_fixes` (migration 0036).
- [x] PR `Fixes #N` moves the incident to `fix_proposed` (#282).
- [x] On `resolved/fixed`, write one `risk` lesson (cause, fix PR, guard),
      scoped to the platform project and the roles involved.
- [x] Regression after `fixed`: `critical`, the email names the earlier lesson
      and fix. After `stopped_occurring`: `high`, the email says no fix was
      merged.

## Chunk 7: HQ note and ops list (D8)

Files: `web/lib/incidents.ts`, the Needs-you note, `web/app/admin/incidents/page.tsx`,
`web/scripts/incidents-test.cjs`. Tenant note in #280; operator list in #278.

- [x] Tenant note from `incident_impacts` filtered by `tenant_id`: what,
      since when, "we're on it"; "fixed" for 24 h. While still open but
      quiet for an hour, it says "no failures since" instead of "failing".
- [x] Operator list (operator-only route).
- [x] Tests: tenant A never sees tenant B's impact; no incident ids or
      internals in the tenant note.

## Chunk 8: Acceptance

- [ ] Replay #269 in a Neon branch (never production data in place):
      proposal § Success, end to end, with the evidence on the epic.
- [ ] Note any manual step and file it.
