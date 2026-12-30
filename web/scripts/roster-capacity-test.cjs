/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const root = path.join(__dirname, "..");
const modulesDir = process.env.MINIONS_WEB_NODE_MODULES ?? path.join(root, "node_modules");
const ts = require(path.join(modulesDir, "typescript"));

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(root, file), "utf8");
  const compiled = ts.transpileModule(source, {
    fileName: "test.ts",
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

test("bench capacity counts directory members by the shared recorded-work predicate (#791)", () => {
  const rosterCapacity = load("lib/roster-capacity.ts");
  const pools = load("lib/pools.ts");
  const sentry = load("lib/sentry.ts");
  const schemas = load("lib/schemas.ts");
  const decisionsInbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
  const lively = load("lib/lively-home.ts", {
    "./failure-events": load("lib/failure-events.ts"),
    "./sentry": sentry,
    "./schemas": schemas,
    "./decisions-inbox": decisionsInbox,
  });
  const actedAt = "2026-12-14T17:00:00.000Z";
  const agents = [
    { role: "manager", seats: 1, project: "demo-site", in_flight: false, status: "available", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
    { role: "engineer", seats: 2, project: null, in_flight: false, status: "available", live_run: null, errored: false, last_event_at: null, recent_events: [] },
    { role: "intern", seats: 1, project: null, in_flight: true, status: "running", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
    { role: "qa_engineer", seats: 1, project: null, in_flight: false, status: "blocked", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
  ];

  const capacity = rosterCapacity.buildRosterCapacity(agents, lively.agentHasActivity);
  // Members, not seats: bucket totals sum to the directory count (4),
  // NOT to countSeats (5) — the bench used to report the seat total, a
  // third number next to the Roster's rows and the strip's people (#791).
  const totalMembers = capacity.reduce((total, bucket) => total + bucket.total, 0);
  assert.equal(totalMembers, agents.length);
  assert.equal(rosterCapacity.countSeats(agents), 5);
  const totalActed = capacity.reduce((total, bucket) => total + bucket.assigned, 0);
  assert.equal(totalActed, lively.crewCounts(agents).acted);
  assert.equal(totalActed, 3);
  assert.equal(capacity.find((bucket) => bucket.bucket === "delivery").total, 3);
  assert.equal(capacity.find((bucket) => bucket.bucket === "delivery").assigned, 2);

  const poolCapacity = pools.computePoolCapacity(agents);
  const engineering = poolCapacity.find((pool) => pool.pool === "engineering");
  const qa = poolCapacity.find((pool) => pool.pool === "qa");
  assert.deepEqual(
    [engineering.available, engineering.running, engineering.assigned],
    [2, 1, 0],
  );
  assert.equal(qa.blocked, 1);
});
