/* eslint-disable @typescript-eslint/no-require-imports */
// Lanes (openspec always-busy-crew, task 1): a lane is working only because a
// record says so, and an idle lane says why.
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
    exports: mod, Date, console, Promise, Map, Set,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sentry = load("lib/sentry.ts");
const schemas = load("lib/schemas.ts");
const decisionsInbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const lively = load("lib/lively-home.ts", { "./failure-events": load("lib/failure-events.ts"), "./sentry": sentry, "./schemas": schemas, "./decisions-inbox": decisionsInbox });
const lanes = load("lib/lanes.ts", { "./lively-home": lively });

const NOW = new Date("2026-12-15T12:00:00.000Z");
const ago = (min) => new Date(NOW.getTime() - min * 60000).toISOString();
const empty = { tasks: [], items: [], reviews: [], sweeps: [], paused: false };
const row = (rows, lane) => rows.find((r) => r.lane === lane);

test("there are nine lanes, in a fixed order", () => {
  const rows = lanes.buildLaneRows(empty);
  assert.equal(rows.length, 9);
  assert.deepEqual([...rows.map((r) => r.lane)], [...lanes.LANES]);
});

test("a lane is never working without a record", () => {
  const rows = lanes.buildLaneRows(empty);
  assert.ok(rows.every((r) => r.state === "idle"));
});

test("an in-progress task makes its lane working and names the work", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    tasks: [{ project: "p", category: "bug", owner_role: "engineer", title: "Fix the login redirect", status: "in_progress", updated_at: ago(5) }],
  });
  const bug = row(rows, "bug");
  assert.equal(bug.state, "working");
  assert.equal(lanes.laneLine(bug, NOW.getTime()), "Working on Fix the login redirect · 5m ago");
});

test("a queued task is ready, not working", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    tasks: [{ project: "p", category: "feature", owner_role: "engineer", title: "Add search", status: "queued", updated_at: ago(1) }],
  });
  const feature = row(rows, "feature");
  assert.equal(feature.state, "queued");
  assert.equal(lanes.laneLine(feature, NOW.getTime()), "1 ready, not started");
});

test("the security champion's task is a security task whatever its category", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    tasks: [{ project: "p", category: "bug", owner_role: "security_champion", title: "Rotate a key", status: "in_progress", updated_at: ago(1) }],
  });
  assert.equal(row(rows, "security").state, "working");
  assert.equal(row(rows, "bug").state, "idle");
});

test("a started initiative item is working in the lane of the collector that found it", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    items: [{ project: "p", kind: "chore", source: "dependabot", title: "Bump a library", state: "started", tier: "auto" }],
  });
  assert.equal(row(rows, "infrastructure").state, "working");
});

test("a PR under crew review is the review lane working; an approved one is not", () => {
  const working = lanes.buildLaneRows({
    ...empty,
    reviews: [{ project: "p", pr_url: "https://example.test/pr/7", pr_number: 7, review_status: "reviewing", updated_at: ago(2) }],
  });
  const review = row(working, "review");
  assert.equal(review.state, "working");
  assert.equal(lanes.laneLine(review, NOW.getTime()), "Working on PR #7 · 2m ago");
  const done = lanes.buildLaneRows({
    ...empty,
    reviews: [{ project: "p", pr_url: null, pr_number: 7, review_status: "crew_approved", updated_at: null }],
  });
  assert.equal(row(done, "review").state, "idle");
});

test("an idle lane says when it was swept and that nothing was found", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    sweeps: [{ project: "p", lane: "incident", swept_at: ago(12), signals_found: 0, outcome: "nothing_found", detail: null }],
  });
  const incident = row(rows, "incident");
  assert.equal(incident.idle.reason, "swept_nothing_found");
  assert.equal(lanes.laneLine(incident, NOW.getTime()), "Swept 12m ago, nothing found");
});

test("signals that were found but not yet filed are not 'nothing found'", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    sweeps: [{ project: "p", lane: "devops", swept_at: ago(3), signals_found: 2, outcome: "found", detail: null }],
  });
  assert.equal(row(rows, "devops").idle.reason, "swept_signals_waiting");
});

test("a failed or skipped sweep is reported as one, never as empty", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    sweeps: [{ project: "p", lane: "devops", swept_at: ago(3), signals_found: 0, outcome: "skipped", detail: "ci: no github" }],
  });
  const devops = row(rows, "devops");
  assert.equal(devops.idle.reason, "sweep_failed");
  assert.match(lanes.laneLine(devops, NOW.getTime()), /ci: no github/);
});

test("a lane with a collector that has not run is not swept yet; a lane with none says so", () => {
  const rows = lanes.buildLaneRows(empty);
  assert.equal(row(rows, "incident").idle.reason, "never_swept");
  assert.equal(row(rows, "feature").idle.reason, "no_source");
  assert.equal(row(rows, "security").idle.reason, "never_swept"); // the security collector covers it
  assert.equal(row(rows, "review").idle.reason, "no_source");
});

test("an owner-tier proposal means the lane is waiting on the owner", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    items: [{ project: "p", kind: "feature", source: null, title: "Add a dashboard", state: "proposed", tier: "owner" }],
  });
  const feature = row(rows, "feature");
  assert.equal(feature.state, "idle");
  assert.equal(lanes.laneLine(feature, NOW.getTime()), "Waiting on you");
});

test("a paused project shows paused on its idle lanes, but working work still shows", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    paused: true,
    tasks: [{ project: "p", category: "bug", owner_role: "engineer", title: "Fix x", status: "in_progress", updated_at: ago(1) }],
  });
  assert.equal(row(rows, "bug").state, "working");
  assert.equal(row(rows, "devops").idle.reason, "paused");
});

test("a launch budget hold shows on idle lanes, never over work that is going on", () => {
  const rows = lanes.buildLaneRows({
    ...empty,
    budgetHeld: true,
    tasks: [{ project: "p", category: "bug", owner_role: "engineer", title: "Fix x", status: "in_progress", updated_at: ago(1) }],
  });
  assert.equal(row(rows, "bug").state, "working");
  const idle = row(rows, "devops");
  assert.equal(idle.idle.reason, "budget_hold");
  assert.equal(lanes.laneLine(idle, NOW.getTime()), "Waiting: launch spend is on hold");
  assert.equal(row(lanes.buildLaneRows({ ...empty, budgetHeld: false }), "devops").idle.reason, "never_swept");
  // paused outranks the hold: the owner's own pause is the stronger statement
  assert.equal(row(lanes.buildLaneRows({ ...empty, paused: true, budgetHeld: true }), "devops").idle.reason, "paused");
});

test("the TypeScript mapping matches the Python one", () => {
  const py = fs.readFileSync(path.join(__dirname, "../../src/minions/lanes/model.py"), "utf8");
  const block = py.slice(py.indexOf("COLLECTOR_LANE"), py.indexOf("}", py.indexOf("COLLECTOR_LANE")));
  const pyMap = Object.fromEntries([...block.matchAll(/"(\w+)":\s*"(\w+)"/g)].map((m) => [m[1], m[2]]));
  assert.deepEqual({ ...lanes.COLLECTOR_LANE }, pyMap);
  const lanesBlock = py.slice(py.indexOf("LANES: tuple"), py.indexOf(")", py.indexOf("LANES: tuple")));
  assert.deepEqual([...lanes.LANES], [...lanesBlock.matchAll(/"(\w+)"/g)].map((m) => m[1]));
  const migration = fs.readFileSync(path.join(__dirname, "../../src/minions/db/migrations/0042_lane_sweeps.sql"), "utf8");
  for (const l of lanes.LANES) assert.ok(migration.includes(`'${l}'`), l);
});

test("loading the board never throws: a missing table hides the board", async () => {
  const db = async () => {
    throw new Error('relation "lane_sweeps" does not exist');
  };
  const quiet = console.error;
  console.error = () => {};
  try {
    assert.equal(await lanes.loadLaneBoard(db, "t"), null);
  } finally {
    console.error = quiet;
  }
});

test("every read is scoped to the tenant", async () => {
  const seen = [];
  const db = async (strings, ...values) => {
    seen.push({ q: strings.join("?"), values });
    return [];
  };
  assert.deepEqual(JSON.parse(JSON.stringify(await lanes.loadLaneBoard(db, "tenant-a"))), []);
  assert.equal(seen.length, 7);
  for (const s of seen) {
    assert.match(s.q, /tenant_id = \?/);
    assert.ok(s.values.includes("tenant-a"));
  }
});

test("the board renders each lane with its plain line", () => {
  const board = load("components/home/LaneBoard.tsx", {
    "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData }) },
    react: { ...React },
    "@/lib/lanes": lanes,
    "@/lib/lively-home": lively,
  });
  const rows = lanes.buildLaneRows({
    ...empty,
    tasks: [
      { project: "p", category: "bug", owner_role: "engineer", owner_display_name: "Sasha", estimated_effort: "s", sprint_number: 4, title: "Fix the login redirect", status: "in_progress", updated_at: ago(5) },
      { project: "p", category: "feature", owner_role: "engineer", title: "Old abandoned task", status: "in_progress", updated_at: ago(60 * 24 * 40) },
    ],
    sweeps: [{ project: "p", lane: "incident", swept_at: ago(12), signals_found: 0, outcome: "nothing_found", detail: null }],
  });
  const html = renderToStaticMarkup(
    React.createElement(board.LaneBoard, { initial: [{ project: "demo-site", rows }], renderedAt: NOW.toISOString() }),
  );
  // Idle lanes sit folded under the table, so only their count shows at first.
  for (const text of ["Crew lanes", "Lane", "Status", "Who", "Size", "Priority", "Since", "Bug fixes", "Fix the login redirect", "Sasha", "S", "a few hours", "Sprint 4", "stale: untouched 40d ago", "7 idle lanes: why"]) {
    assert.ok(html.includes(text), text);
  }
  assert.equal(renderToStaticMarkup(React.createElement(board.LaneBoard, { initial: [], renderedAt: NOW.toISOString() })), "");
});
