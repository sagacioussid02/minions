process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #245: the jobs list collapses repeated identical failures into
// one counted group, shows status counts, and pins the next run at top.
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
const panel = load("components/crew/JobsPanel.tsx", {
  "@/lib/job-queries": q,
  "@/lib/error-presentation": ep,
});

const NOW = new Date("2026-12-08T12:00:00Z");
const ERR =
  "1 validation error for QuestionRecord status Field required [type=missing, input_value={'role': 'assistant'}, input_type=dict]";

function job(overrides = {}) {
  return {
    id: "j1", kind: "scrum", project: "demo-site", status: "dead",
    run_at: "2026-12-08T11:00:00.000Z", attempts: 3, max_attempts: 3, outcome: null,
    last_error: ERR, created_at: "2026-12-08T11:00:00.000Z", finished_at: "2026-12-08T11:03:00.000Z",
    pinned: true, ...overrides,
  };
}

test("25 identical dead scrums collapse into one group of 25", () => {
  const jobs = Array.from({ length: 25 }, (_, i) => job({ id: `d${i}` }));
  const groups = q.groupJobs(jobs);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].count, 25);
  assert.equal(groups[0].status, "dead");
  assert.equal(groups[0].pinned, true);
  assert.equal(groups[0].members.length, 25);
});

test("different errors or kinds stay in different groups", () => {
  const groups = q.groupJobs([
    job({ id: "a" }),
    job({ id: "b", last_error: "Connection unexpectedly closed" }),
    job({ id: "c", kind: "pr_sync" }),
    job({ id: "d", status: "succeeded", outcome: "synced: 2 changed", last_error: null, pinned: false }),
  ]);
  assert.equal(groups.length, 4);
});

test("the next run is the earliest queued job; counts split retrying out", () => {
  const jobs = [
    job({ id: "dead1" }),
    job({ id: "p2", status: "pending", last_error: null, pinned: false, run_at: "2026-12-08T13:00:00.000Z", finished_at: null, attempts: 0 }),
    job({ id: "p1", status: "pending", last_error: null, pinned: false, run_at: "2026-12-08T12:30:00.000Z", finished_at: null, attempts: 0 }),
    job({ id: "r1", status: "pending", last_error: "LLM 529", pinned: false, run_at: "2026-12-08T12:05:00.000Z", finished_at: null, attempts: 1 }),
  ];
  assert.equal(q.nextRun(jobs).id, "r1");
  const counts = q.jobStatusCounts(jobs);
  assert.equal(counts.all, 4);
  assert.equal(counts.dead, 1);
  assert.equal(counts.pending, 2);
  assert.equal(counts.retrying, 1);
});

test("the panel shows one grouped row, the counts, and the next run first", () => {
  const jobs = [
    ...Array.from({ length: 25 }, (_, i) => job({ id: `d${i}` })),
    job({
      id: "next", status: "pending", last_error: null, pinned: false, attempts: 0,
      run_at: "2026-12-08T12:09:00.000Z", finished_at: null,
    }),
  ];
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs, now: NOW }));
  assert.match(html, /×25 runs/);
  assert.match(html, /Next run:/);
  assert.match(html, /Failed 25/);
  assert.ok(html.indexOf("Next run:") < html.indexOf("×25 runs"), "next run is above the failure group");
  // The next run keeps its own row in the list as well as the banner.
  assert.equal((html.match(/data-job-status="pending"/g) ?? []).length, 1);
});


test("recent job query includes all queued and running work beyond the history window", async () => {
  const calls = [];
  const olderPlanning = job({
    id: "older-plan", kind: "weekly_planning", status: "pending",
    last_error: null, pinned: false, attempts: 0, finished_at: null,
    run_at: "2026-12-08T12:30:00Z",
  });
  const newerReview = job({
    id: "newer-review", kind: "pr_sync", status: "pending",
    last_error: null, pinned: false, attempts: 0, finished_at: null,
    run_at: "2026-12-08T13:00:00Z",
  });
  const jobs = await q.recentJobs(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return calls.length === 1 ? [newerReview, olderPlanning] : [];
  }, "tenant-a", 20);
  const query = calls[0].text;
  assert.match(query, /WITH recent_ids AS \([\s\S]+?j\.tenant_id = \?::uuid[\s\S]+?ORDER BY j\.created_at DESC, j\.id DESC\s+LIMIT \?\s+\)/);
  // #800: active work still bypasses the history window; only a clean
  // site check in flight is left out, as the counts leave it out.
  assert.match(query, /FROM jobs j\s+WHERE j\.tenant_id = \?::uuid[\s\S]+?j\.status IN \('pending', 'running'\)\s+AND NOT \(j\.kind = 'site_sentry' AND j\.last_error IS NULL[\s\S]+?site_sentry_deploy:%'\)\)\s+OR j\.id IN \(SELECT id FROM recent_ids\)/);
  assert.deepEqual(calls[0].values, ["tenant-a", 20, "tenant-a"]);
  assert.equal(q.nextRun(jobs).id, "older-plan");
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs, now: NOW }));
  assert.match(html, /active \+ recent history/);
  assert.match(html, /Pending 2/);
  assert.equal((html.match(/data-job-status="pending"/g) ?? []).length, 2);
  assert.match(html, /Next run: [\s\S]*Sprint planning/);
});
