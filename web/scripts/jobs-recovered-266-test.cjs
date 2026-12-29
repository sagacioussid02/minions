process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #266: a failure the same job has since recovered from reads as
// history, not a current failure — visible on the row without opening the
// group, and out of the Failed count.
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

const NOW = new Date("2026-12-09T22:00:00Z");
const ERR = "pr_sync failed: Connection unexpectedly closed";

function job(overrides = {}) {
  return {
    id: "j1", kind: "pr_sync", project: "demo-site", status: "dead",
    run_at: "2026-12-09T18:45:00.000Z", attempts: 3, max_attempts: 3, outcome: null,
    last_error: ERR, created_at: "2026-12-09T18:45:00.000Z", finished_at: "2026-12-09T18:45:00.000Z",
    pinned: false, recovered_at: null, ...overrides,
  };
}

// The Dec 9 shape: two failures, then the fix lands and every sync succeeds.
const RECOVERED = "2026-12-09T21:05:00.000Z";
const recoveredFailures = [
  job({ id: "f1", finished_at: "2026-12-09T18:45:00.000Z", recovered_at: RECOVERED }),
  job({ id: "f2", finished_at: "2026-12-09T20:01:00.000Z", recovered_at: RECOVERED }),
];
const successes = [
  job({ id: "s1", status: "succeeded", last_error: null, outcome: "synced: 0 changed", finished_at: RECOVERED }),
  job({ id: "s2", status: "succeeded", last_error: null, outcome: "synced: 0 changed", finished_at: "2026-12-09T21:35:00.000Z" }),
];

test("a recovered failure has its own status key and leaves the Failed count", () => {
  assert.equal(q.jobStatusKey(recoveredFailures[0]), "recovered");
  assert.equal(q.jobStatusKey(job()), "dead");
  const counts = q.jobStatusCounts([...recoveredFailures, ...successes]);
  assert.equal(counts.dead, undefined);
  assert.equal(counts.recovered, 2);
  assert.equal(counts.succeeded, 2);
});

test("recovered and current failures with the same error never share a group", () => {
  const live = job({ id: "live", finished_at: "2026-12-09T21:50:00.000Z", pinned: true });
  const groups = q.groupJobs([...recoveredFailures, live]);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].latest.id, "live", "the unrecovered failure stays pinned first");
  assert.equal(groups[1].count, 2);
});

test("the panel shows the recovery on the group without opening it", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, { jobs: [...recoveredFailures, ...successes], now: NOW }),
  );
  assert.doesNotMatch(html, /Failed \d/, "no Failed filter count for superseded failures");
  assert.match(html, /Recovered 2/);
  assert.match(html, /Failed · recovered/);
  // The summary (visible while the group is closed) names both times.
  const group = html.slice(html.indexOf('data-job-status="recovered"'));
  const summary = group.slice(group.indexOf("<summary"), group.indexOf("</summary>"));
  assert.match(summary, /succeeded since · 55 minutes ago/);
  assert.match(summary, /last failed 2 hours ago/);
  assert.match(summary, new RegExp(`data-job-recovered-at="${RECOVERED}"`));
  assert.equal((html.match(/data-job-status="recovered"/g) ?? []).length, 1);
});

test("a single recovered failure says so on its row too", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, { jobs: [recoveredFailures[1], successes[0]], now: NOW }),
  );
  assert.match(html, /data-job-status="recovered"/);
  assert.match(html, /succeeded since · 55 minutes ago/);
  assert.match(html, /failed 2 hours ago/);
});

test("a failure with nothing since stays a current failure", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, { jobs: [job({ pinned: true })], now: NOW }),
  );
  assert.match(html, /Failed 1/);
  assert.doesNotMatch(html, /recovered/i);
  assert.doesNotMatch(html, /succeeded since/);
});

test("the recent-jobs query reads recovered_at from the table", async () => {
  const seen = [];
  const db = async (strings) => {
    const text = strings.join("?");
    seen.push(text);
    if (/AS recovered_at/.test(text)) {
      return [{ ...recoveredFailures[0], recovered_at: new Date(RECOVERED) }];
    }
    return [];
  };
  const rows = await q.recentJobs(db, "00000000-0000-0000-0000-000000000000");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].recovered_at, RECOVERED);
  assert.equal(q.jobStatusKey(rows[0]), "recovered");
  const recentSql = seen.find((t) => /AS recovered_at/.test(t));
  assert.match(recentSql, /s\.tenant_id = j\.tenant_id/, "recovery lookup stays inside the tenant");
  assert.match(recentSql, /s\.finished_at > j\.finished_at/);
});
