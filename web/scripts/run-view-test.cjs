/* eslint-disable @typescript-eslint/no-require-imports */
// run-records D6: the Now strip and the run page say what is true now, flag
// a stall after 15 minutes without a heartbeat, and never show an ETA.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(WEB, file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const rv = load("lib/run-view.ts");
const NOW = Date.parse("2026-12-17T12:00:00Z");
const minus = (min) => new Date(NOW - min * 60 * 1000).toISOString();

function run(over = {}) {
  return {
    id: "r-1", project: "demo-site", kind: "sprint_task", parent_id: null,
    title: "Sprint task: Add pricing page", actor: "engineer@demo-site",
    state: "running", waiting_on: null, failure: null, attempts: 1,
    heartbeat_at: minus(2), created_at: minus(30), started_at: minus(20),
    finished_at: null, updated_at: minus(2), last_step: "engineer",
    ...over,
  };
}

test("a waiting run says on what and since when", () => {
  const line = rv.nowLine(
    run({ state: "waiting", waiting_on: { kind: "review", summary: "QA review on PR #12", since: minus(180) } }),
    NOW,
  );
  assert.equal(line.tone, "waiting");
  assert.equal(line.text, "Waiting on QA review on PR #12 · 3h");
});

test("a running run names its step and when it started", () => {
  const line = rv.nowLine(run(), NOW);
  assert.equal(line.tone, "running");
  assert.equal(line.text, "Running · engineer · started 20m ago");
});

test("no heartbeat for 15 minutes is a stall at the last step", () => {
  assert.equal(rv.isStalled(run({ heartbeat_at: minus(14) }), NOW), false);
  const stalled = run({ heartbeat_at: minus(16) });
  assert.equal(rv.isStalled(stalled, NOW), true);
  assert.equal(rv.nowLine(stalled, NOW).text, "Stalled at engineer · no sign of life for 16m");
  // Only running runs stall: a run waiting on a person is not stalled.
  assert.equal(rv.isStalled(run({ state: "waiting", heartbeat_at: minus(600) }), NOW), false);
});

test("a run with no heartbeat falls back to when it started", () => {
  assert.equal(rv.isStalled(run({ heartbeat_at: null, started_at: minus(40) }), NOW), true);
});

test("a queued run says Queued, not a guess", () => {
  assert.deepEqual({ ...rv.nowLine(run({ state: "queued", started_at: null, last_step: null }), NOW) }, {
    tone: "queued",
    text: "Queued",
  });
});

test("nothing running says so and when the last run finished", () => {
  assert.equal(rv.nothingRunningLine(minus(90), NOW), "Nothing running. The last run finished 1h ago.");
  assert.equal(rv.nothingRunningLine(null, NOW), "Nothing running.");
});

test("stalled runs sort first, then running, waiting, queued", () => {
  const order = rv
    .orderLive(
      [
        run({ id: "q", state: "queued" }),
        run({ id: "w", state: "waiting", waiting_on: { kind: "ci", summary: "CI" } }),
        run({ id: "r" }),
        run({ id: "s", heartbeat_at: minus(60) }),
      ],
      NOW,
    )
    .map((r) => r.id);
  assert.deepEqual([...order], ["s", "r", "w", "q"]);
});

test("event lines read the detail keys runs/api.py writes", () => {
  const at = minus(1);
  assert.equal(
    rv.eventLine({ id: 1, at, step: "engineer", status: "retried", detail: { failure: { step: "engineer", kind: "machinery", summary: "unparsable reply" } } }),
    "Retried after engineer failed: unparsable reply",
  );
  assert.equal(rv.eventLine({ id: 2, at, step: "wait", status: "waiting", detail: { kind: "ci", summary: "CI on PR #3" } }), "Waiting on CI on PR #3");
  assert.equal(rv.eventLine({ id: 3, at, step: "merge", status: "failed", detail: { kind: "policy", summary: "high risk" } }), "Failed at merge: high risk");
  assert.equal(rv.eventLine({ id: 4, at, step: "run", status: "started", detail: { attempt: 1 } }), "Started");
  assert.equal(rv.eventLine({ id: 5, at, step: "engineer", status: "note", detail: { text: "opened PR #3" } }), "opened PR #3");
});

test("a machinery failure tells the owner they don't need to act", () => {
  assert.match(rv.failureKindLine("machinery"), /don't need to act/);
});

test("the strip and run page never show an ETA", () => {
  for (const file of ["lib/run-view.ts", "components/project/NowStrip.tsx", "app/hq/runs/[id]/page.tsx"]) {
    const source = fs.readFileSync(path.join(WEB, file), "utf8").replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, "");
    assert.doesNotMatch(source, /\bETA\b|estimat|remaining|expected to (finish|complete)|will finish|left to go/i, file);
  }
});

test("the project page shows the Now strip", () => {
  const page = fs.readFileSync(path.join(WEB, "app/hq/projects/[slug]/page.tsx"), "utf8");
  assert.match(page, /<NowStrip live=\{data\.live\}/);
});

test("run queries are scoped to the tenant", () => {
  const source = fs.readFileSync(path.join(WEB, "lib/runs.ts"), "utf8");
  for (const fn of ["nowAndWaiting", "loadRun"]) {
    const body = source.slice(source.indexOf(`export async function ${fn}`));
    const end = body.indexOf("\n}\n");
    const queries = body.slice(0, end).split("s`").slice(1).map((q) => q.slice(0, q.indexOf("`")));
    assert.ok(queries.length >= 2, fn);
    for (const q of queries) assert.match(q, /tenant_id = \$\{tid\}::uuid/, `${fn}: ${q.slice(0, 60)}`);
  }
});
