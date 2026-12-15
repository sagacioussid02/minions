/* eslint-disable @typescript-eslint/no-require-imports */
// self-healing-ops D1b: /admin/incidents says when the sweep and watchdog last ran.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, Date, Map, Number, String, Boolean });
  return mod;
}

const ops = load("lib/ops-health.ts");
const NOW = new Date("2026-12-10T20:00:00Z");
const minus = (min) => new Date(NOW.getTime() - min * 60000).toISOString();
const hb = (o = {}) => ({
  component: "incident_sweep", lastRunAt: minus(3), lastOkAt: minus(3), lastError: null,
  outageStartedAt: null, outageReason: null, ...o,
});
const plain = (v) => JSON.parse(JSON.stringify(v));

test("a sweep that ran a few minutes ago is green", () => {
  assert.deepEqual(plain(ops.sweepFreshness(hb(), NOW)), { tone: "ok", label: "last ran 3 min ago" });
});

test("a sweep with no heartbeat is red", () => {
  assert.deepEqual(plain(ops.sweepFreshness(null, NOW)), { tone: "bad", label: "never ran" });
});

test("a sweep quiet past 30 minutes reads as stopped", () => {
  const f = ops.sweepFreshness(hb({ lastRunAt: minus(45), lastOkAt: minus(45) }), NOW);
  assert.deepEqual(plain(f), { tone: "bad", label: "stopped: last ran 45 min ago" });
});

test("a sweep that runs but keeps failing reads as failing", () => {
  const f = ops.sweepFreshness(hb({ lastRunAt: minus(2), lastOkAt: minus(180), lastError: "x" }), NOW);
  assert.deepEqual(plain(f), { tone: "bad", label: "failing since 3 h ago" });
});

test("a sweep that never succeeded says so", () => {
  const f = ops.sweepFreshness(hb({ lastOkAt: null }), NOW);
  assert.equal(f.tone, "bad");
  assert.match(f.label, /never succeeded/);
});

test("the hourly watchdog gets two hours before it reads as late", () => {
  assert.equal(ops.watchdogFreshness(hb({ lastRunAt: minus(90) }), NOW).tone, "ok");
  assert.equal(ops.watchdogFreshness(hb({ lastRunAt: minus(150) }), NOW).tone, "bad");
});

test("heartbeat rows from Postgres become ISO strings", () => {
  const h = ops.heartbeatFromRow({
    component: "watchdog", last_run_at: new Date(minus(5)), last_ok_at: null, last_error: null,
    outage_started_at: new Date(minus(60)), outage_reason: "queue stuck",
  });
  assert.equal(h.lastRunAt, minus(5));
  assert.equal(h.outageStartedAt, minus(60));
  assert.equal(h.lastOkAt, null);
});

test("readOpsHealth assembles the page from three queries", async () => {
  const calls = [];
  const db = async (strings) => {
    const q = strings.join("?");
    calls.push(q);
    if (q.includes("FROM ops_heartbeats")) {
      return [{ component: "incident_sweep", last_run_at: new Date(minus(4)), last_ok_at: new Date(minus(4)), last_error: null, outage_started_at: null, outage_reason: null }];
    }
    if (q.includes("FROM jobs")) return [{ count: 2, oldest: new Date(minus(50)) }];
    return [{ id: "i1", summary: "pr_sync: KeyError <name>", severity: "high", status: "open", regression: false, first_seen: new Date(minus(300)), last_seen: new Date(minus(10)), occurrences: 6, resolution: null, tenants: 1 }];
  };
  const h = await ops.readOpsHealth(db, NOW);
  assert.equal(calls.length, 3);
  assert.equal(h.sweep.lastOkAt, minus(4));
  assert.equal(h.watchdog, null);
  assert.deepEqual(plain(h.overdue), { count: 2, oldest: minus(50) });
  assert.equal(h.incidents[0].tenants, 1);
  assert.equal(h.incidents[0].occurrences, 6);
});

test("ago is coarse past two hours", () => {
  assert.equal(ops.ago(minus(0), NOW), "just now");
  assert.equal(ops.ago(minus(119), NOW), "119 min ago");
  assert.equal(ops.ago(minus(60 * 30), NOW), "30 h ago");
  assert.equal(ops.ago(minus(60 * 24 * 3), NOW), "3 days ago");
});
