/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #212, WS5: HQ shows tenant next runs and job history from the queue.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const { withHumanize } = require("./humanize-module.cjs");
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
    require: (name) => (name in imports ? imports[name] : withHumanize(name, require)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const q = load("lib/job-queries.ts", { "./cron-schedule": cron });
const panel = load("components/crew/JobsPanel.tsx", { "@/lib/job-queries": q });
const renderer = load("lib/activity-renderer.ts", { "./roles": load("lib/roles.ts") });

const NOW = new Date("2026-12-08T12:00:00Z");
const plain = (v) => JSON.parse(JSON.stringify(v));

function job(overrides = {}) {
  return {
    id: "j1", kind: "weekly_planning", project: "hello-minions", status: "succeeded",
    run_at: "2026-12-08T11:00:00.000Z", attempts: 1, max_attempts: 3, outcome: null,
    last_error: null, created_at: "2026-12-08T11:00:00.000Z", finished_at: "2026-12-08T11:03:00.000Z",
    pinned: false, ...overrides,
  };
}

// ---- next runs from the queue ----------------------------------------------------

test("a pending job is the next run, with its real time", () => {
  const s = q.ritualStateFromRow({ project: "p", status: "pending", run_at: new Date("2026-12-09T14:00:00Z"), pending_sprint: null }, "scrum");
  assert.equal(q.describeRitualState(s, NOW), "Wed 14:00 UTC (in 1d 2h)");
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
  assert.ok(long.text.length <= 161, "an unknown error shows a clipped sentence");
  // #244: a known error becomes a sentence; the raw text stays behind "details".
  const retrying = q.jobNote(job({ status: "pending", last_error: "LLM 529", outcome: null }));
  assert.equal(retrying.text, "The AI provider was busy (rate limited); it will be retried.");
  const pydantic = q.jobNote(job({ status: "dead", last_error: "1 validation error for QuestionRecord\nstatus\n  Field required [type=missing, input_value={'role': 'assistant'}]" }));
  assert.equal(pydantic.text, "A stored QuestionRecord record didn't match the expected format (status).");
  assert.equal(pydantic.kind, "ValidationError");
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
  // #244: one vocabulary; a job out of retries is "failed" everywhere.
  assert.match(html, /data-job-status="failed"/);
  assert.doesNotMatch(html, />dead</);
  assert.match(html, /Engineer run/);
  assert.match(html, /acceptance test/);
  assert.match(html, /try 3\/3/);
  assert.match(html, /data-job-status="retrying"/);
  assert.match(html, /The AI provider was busy/);
  assert.match(html, /<pre[^>]*>LLM 529<\/pre>/, "the raw error stays behind details");
  assert.match(html, /submitted proposal abc/);
  assert.ok(html.indexOf('data-job-status="failed"') < html.indexOf('data-job-status="retrying"'));
});

test("an empty history says so", () => {
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs: [], now: NOW }));
  assert.match(html, /No jobs have run/);
});

// ---- activity feed ------------------------------------------------------------------

test("job failures render as readable incidents in the feed", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "hello-minions", role: null, decision_id: null, decision_summary: null, crew: "job:scrum", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "job_dead", error: "boom", payload: { kind: "scrum", attempt: 3, max_attempts: 3 } }),
    "Scrum for hello-minions FAILED, out of retries (try 3 of 3): boom",
  );
  assert.equal(
    renderer.describe({ ...base, event: "job_retrying", error: "LLM 529", payload: { kind: "weekly_planning", attempt: 1, max_attempts: 3 } }),
    "Sprint planning for hello-minions failed, will retry (try 1 of 3): The AI provider was busy (rate limited); it will be retried.",
  );
  assert.equal(
    renderer.describe({ ...base, event: "job_succeeded", error: null, payload: { kind: "scrum", outcome: "recorded" } }),
    "Scrum for hello-minions done: recorded",
  );
});

test("an LLM fallback renders as a degraded-mode incident", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "hello-minions", role: null, decision_id: null, decision_summary: null, crew: "planning", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "llm_fallback", error: "anthropic: AuthenticationError: 401 invalid x-api-key", payload: { step: "openrouter", kind: "provider", model: "openrouter/anthropic/claude-sonnet-4.6" } }),
    "LLM DEGRADED for hello-minions: running on openrouter (openrouter/anthropic/claude-sonnet-4.6). The AI provider rejected the API key.",
  );
});

test("a failed owner notification renders as an incident (#226)", () => {
  const base = { id: 1, ts: NOW.toISOString(), project: "hello-minions", role: null, decision_id: "d", decision_summary: null, crew: "weekly_planning", run_id: "r" };
  assert.equal(
    renderer.describe({ ...base, event: "notification_failed", error: "Connection unexpectedly closed", payload: { sprint_number: 6 } }),
    "Sprint 6 proposal for hello-minions is waiting, but the owner NOTIFICATION FAILED: Lost the connection to the database; it will be retried.",
  );
});

// ---- scoping ----------------------------------------------------------------------

test("the tenant-scoping check covers the jobs table", () => {
  const check = fs.readFileSync(path.join(__dirname, "check-tenant-scoping.mjs"), "utf8");
  assert.match(check, /"jobs"/);
});
