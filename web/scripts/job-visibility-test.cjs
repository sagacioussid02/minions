process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #212, WS5: HQ shows tenant next runs and job history from the queue.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const ep = load("lib/error-presentation.ts");
const q = load("lib/job-queries.ts", { "./cron-schedule": cron, "./error-presentation": ep });
const panel = load("components/crew/JobsPanel.tsx", { "@/lib/job-queries": q, "@/lib/error-presentation": ep });
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": load("lib/roles.ts"), "./error-presentation": ep });

const NOW = new Date("2026-12-08T12:00:00Z");
const plain = (v) => JSON.parse(JSON.stringify(v));

function job(overrides = {}) {
  return {
    id: "j1", kind: "weekly_planning", project: "demo-site", status: "succeeded",
    run_at: "2026-12-08T11:00:00.000Z", attempts: 1, max_attempts: 3, outcome: null,
    last_error: null, created_at: "2026-12-08T11:00:00.000Z", finished_at: "2026-12-08T11:03:00.000Z",
    pinned: false, ...overrides,
  };
}

// ---- next runs from the queue ----------------------------------------------------

test("a pending job is the next run, with its real time", () => {
  const s = q.ritualStateFromRow({ project: "p", status: "pending", run_at: new Date("2026-12-09T14:00:00Z"), pending_sprint: null }, "scrum");
  assert.equal(q.describeRitualState(s, NOW), "Wed 7:00 AM MST (in 1d 2h)");
});

test("a running job reads as running now", () => {
  const s = q.ritualStateFromRow({ project: "p", status: "running", run_at: NOW, pending_sprint: null }, "scrum");
  assert.equal(q.describeRitualState(s, NOW), "running now");
});

test("a due pending job reads as due now", () => {
  const s = q.ritualStateFromRow({ project: "p", status: "pending", run_at: new Date("2026-12-08T11:55:00Z"), pending_sprint: null }, "scrum");
  assert.equal(q.describeRitualState(s, NOW), "due now");
});

test("planning without a job, with a proposal waiting, says what it waits on", () => {
  const s = q.ritualStateFromRow({ project: "p", status: null, run_at: null, pending_sprint: 3 }, "weekly_planning");
  assert.equal(q.describeRitualState(s, NOW), "waiting on your approval of Sprint 3");
});

test("planning paused behind an in-flight sprint says so (#229)", () => {
  const s = q.ritualStateFromRow({ project: "p", status: null, run_at: null, pending_sprint: null, in_flight_sprint: 6 }, "weekly_planning");
  assert.equal(q.describeRitualState(s, NOW), "waiting on Sprint 6 to finish");
  const scrum = q.ritualStateFromRow({ project: "p", status: null, run_at: null, pending_sprint: null, in_flight_sprint: 6 }, "scrum");
  assert.equal(q.describeRitualState(scrum, NOW), "not queued yet");
});

test("a pending proposal never blocks the scrum display", () => {
  const s = q.ritualStateFromRow({ project: "p", status: null, run_at: null, pending_sprint: 3 }, "scrum");
  assert.equal(q.describeRitualState(s, NOW), "not queued yet");
});

test("never 'not scheduled for this workspace' for a tenant", () => {
  for (const status of ["pending", "running", null]) {
    const s = q.ritualStateFromRow({ project: "p", status, run_at: NOW, pending_sprint: null }, "weekly_planning");
    assert.doesNotMatch(q.describeRitualState(s, NOW), /not scheduled for this workspace/);
  }
});

test("several projects are labelled", () => {
  const text = q.describeRitualStates(
    [
      { project: "a", state: "running", runAt: NOW.toISOString() },
      { project: "b", state: "waiting", sprint: 2 },
    ],
    NOW,
  );
  assert.equal(text, "a: running now, b: waiting on your approval of Sprint 2");
});

// ---- job history -------------------------------------------------------------------

test("dead jobs are pinned first and not repeated", () => {
  const dead = job({ id: "d", status: "dead", last_error: "boom" });
  const ordered = q.orderJobs([dead], [job({ id: "a" }), dead, job({ id: "b" })]);
  assert.deepEqual(plain(ordered.map((j) => [j.id, j.pinned])), [["d", true], ["a", false], ["b", false]]);
});

test("the note is the outcome on success and the error on failure, truncated", () => {
  assert.equal(q.jobNote(job({ outcome: "submitted proposal x" })).text, "submitted proposal x");
  const long = q.jobNote(job({ status: "dead", last_error: "e".repeat(800) }));
  assert.equal(long.isError, true);
  assert.equal(long.truncated, true);
  // #244: the visible text is a short headline; the raw error is the detail.
  assert.ok(long.text.length <= 161, `headline too long: ${long.text.length}`);
  assert.equal(long.detail, "e".repeat(800));
  const retrying = q.jobNote(job({ status: "pending", last_error: "LLM 529", outcome: null }));
  assert.equal(retrying.text, "LLM 529");
  assert.equal(q.jobNote(job()), null);
});

test("the Jobs panel shows a dead job, pinned, with its error, without SQL", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, {
      now: NOW,
      jobs: [
        job({ id: "d", kind: "execute_approved", project: null, status: "dead", attempts: 3, last_error: "acceptance test", pinned: true }),
        job({ id: "r", kind: "scrum", status: "pending", attempts: 1, last_error: "LLM 529", finished_at: null, run_at: "2026-12-08T12:05:00.000Z" }),
        job({ id: "s", outcome: "submitted proposal abc" }),
      ],
    }),
  );
  assert.match(html, /data-job-status="dead"/);
  assert.match(html, /Engineer run/);
  assert.match(html, /acceptance test/);
  assert.match(html, /try 3\/3/);
  assert.match(html, /data-job-status="retrying"/);
  assert.match(html, /LLM 529/);
  assert.match(html, /submitted proposal abc/);
  assert.ok(html.indexOf('data-job-status="dead"') < html.indexOf('data-job-status="retrying"'));
});

test("an empty history says so", () => {
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs: [], now: NOW }));
  // #800: "no matching jobs", since routine site checks are left out.
  assert.match(html, /No matching jobs yet/);
});

// ---- activity feed ------------------------------------------------------------------

test("job failures render as readable incidents in the feed", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "demo-site", role: null, decision_id: null, decision_summary: null, crew: "job:scrum", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "job_dead", error: "boom", payload: { kind: "scrum", attempt: 3, max_attempts: 3 } }),
    "Scrum for demo-site FAILED, out of retries (try 3 of 3): boom",
  );
  assert.equal(
    renderer.describe({ ...base, event: "job_retrying", error: "LLM 529", payload: { kind: "weekly_planning", attempt: 1, max_attempts: 3 } }),
    "Sprint planning for demo-site failed, will retry (try 1 of 3): LLM 529",
  );
  assert.equal(
    renderer.describe({ ...base, event: "job_succeeded", error: null, payload: { kind: "scrum", outcome: "recorded" } }),
    "Scrum for demo-site done: recorded",
  );
});

test("an LLM fallback renders as a degraded-mode incident", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "demo-site", role: null, decision_id: null, decision_summary: null, crew: "planning", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "llm_fallback", error: "anthropic: AuthenticationError: 401 invalid x-api-key", payload: { step: "openrouter", kind: "provider", model: "openrouter/anthropic/claude-sonnet-4.6" } }),
    "LLM DEGRADED for demo-site: running on openrouter (openrouter/anthropic/claude-sonnet-4.6) because anthropic: AuthenticationError: 401 invalid x-api-key",
  );
});

test("a failed owner notification renders as an incident (#226)", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "demo-site", role: null, decision_id: "d", decision_summary: null, crew: "weekly_planning", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "notification_failed", error: "Connection unexpectedly closed", payload: { sprint_number: 6 } }),
    "Sprint 6 proposal for demo-site is waiting, but the owner NOTIFICATION FAILED: Connection unexpectedly closed",
  );
});

test("site alerts render in the owner's terms (#262)", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "demo-site", role: null, decision_id: null, decision_summary: null, crew: "site_sentry", run_id: "r" };
  const url = "https://acme-labs.github.io/demo-site/";
  assert.equal(
    renderer.describe({ ...base, event: "site_down", error: "expected 200, got 404", payload: { url, emailed: true } }),
    `SITE DOWN: ${url} failed two checks in a row (expected 200, got 404). Owner emailed.`,
  );
  assert.equal(
    renderer.describe({ ...base, event: "site_down", error: null, payload: { url, emailed: false } }),
    `SITE DOWN: ${url} failed two checks in a row.`,
  );
  assert.equal(
    renderer.describe({ ...base, event: "site_recovered", error: null, payload: { url, emailed: true } }),
    `${url} is back up: two checks in a row passed`,
  );
  assert.equal(
    renderer.describe({ ...base, event: "deploy_check_failed", error: "expected 200, got 404", payload: { sha: "1bcfbde9a8c7" } }),
    "DEPLOY BROKE THE SITE: the deploy 1bcfbde of demo-site failed all 3 checks (expected 200, got 404)",
  );
  assert.equal(
    renderer.describe({ ...base, event: "notification_failed", error: "SMTP said no", payload: { alert: "down", url } }),
    "The site-down email for demo-site FAILED to send: SMTP said no",
  );
  for (const ev of ["site_down", "site_recovered", "deploy_check_failed"]) {
    assert.doesNotMatch(renderer.describe({ ...base, event: ev, error: null, payload: {} }), /_/);
  }
});

test("incidents render for the operator in plain words (#274)", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "", role: null, decision_id: null, decision_summary: null, crew: "incidents", run_id: "r", error: null };
  const summary = "<n> of <n> PRs could not be synced: <url>: manifest not found for project <name>";
  assert.equal(
    renderer.describe({ ...base, event: "incident_opened", payload: { severity: "high", summary, tenants: 1 } }),
    `INCIDENT (HIGH): ${summary}`,
  );
  assert.equal(
    renderer.describe({ ...base, event: "incident_regressed", payload: { severity: "critical", summary, tenants: 2 } }),
    `INCIDENT CAME BACK (CRITICAL): ${summary} across 2 tenants`,
  );
  assert.equal(
    renderer.describe({ ...base, event: "incident_resolved", payload: { summary, resolution: "stopped_occurring" } }),
    `Stopped on its own: ${summary}`,
  );
});

// ---- scoping ----------------------------------------------------------------------

test("the tenant-scoping check covers the jobs table", () => {
  const check = fs.readFileSync(path.join(__dirname, "check-tenant-scoping.mjs"), "utf8");
  assert.match(check, /"jobs"/);
});

// ---- a proposal filed but its owner email failed ------------------------------

test("a succeeded job whose owner email failed is not filed as plain success", () => {
  const j = job({ outcome: "submitted proposal d1; owner notification FAILED: Connection unexpectedly closed" });
  assert.equal(q.emailFailed(j), true);
  assert.equal(q.jobStatusKey(j), "email_failed");
  const note = q.jobNote(j);
  assert.equal(note.isError, true);
  assert.match(note.text, /^submitted proposal d1, but the owner email failed: nobody was told/);
  assert.equal(note.detail, "owner notification FAILED: Connection unexpectedly closed");
  assert.equal(q.jobStatusKey(job({ outcome: "submitted proposal d1" })), "succeeded");
});

test("the jobs panel badges an email failure and offers it as a filter", () => {
  const j = job({ outcome: "submitted proposal d1; owner notification FAILED: boom" });
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs: [j], now: NOW }));
  assert.match(html, /Succeeded · email failed/);
  assert.match(html, /Email failed/);
});

test("a blocked first planning slot shows the analysis reason rather than a next-run date", () => {
  const reason = "waiting for the initial repo analysis to finish";
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, {
    jobs: [job({ status: "pending", attempts: 0, run_at: "2026-12-15T11:00:00.000Z" })],
    planningWait: { "demo-site": reason },
    now: NOW,
  }));
  assert.match(html, /waiting for the initial repo analysis to finish/);
  assert.doesNotMatch(html, /Next run:|2026-12-15T11:00:00.000Z/);
});
