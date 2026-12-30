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
  // Directory dimension: acted/dormant are the history split and sum to
  // crewCounts, on the same totals.
  const totalActed = capacity.reduce((total, bucket) => total + bucket.acted, 0);
  assert.equal(totalActed, lively.crewCounts(agents).acted);
  assert.equal(totalActed, 3);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.dormant, 0), 1);
  // Live dimension: assigned = project assignment or work in flight,
  // NOT history. The manager (project) and the intern (in flight) are
  // assigned; the never-acted shared engineer is available; and the
  // blocked QA engineer — acted, but no project and nothing in flight —
  // is available too, where round 1 counted her assigned.
  const delivery = capacity.find((bucket) => bucket.bucket === "delivery");
  assert.equal(delivery.total, 2);
  assert.equal(delivery.acted, 1);
  assert.equal(delivery.dormant, 1);
  assert.equal(delivery.assigned, 1);
  assert.equal(delivery.available, 1);
  // The manager is in no known pool: she lands in the neutral unknown
  // bucket (#797 r3), not delivery — acted and project-assigned there.
  const unknown = capacity.find((bucket) => bucket.bucket === "unknown");
  assert.equal(unknown.total, 1);
  assert.equal(unknown.acted, 1);
  assert.equal(unknown.assigned, 1);
  assert.equal(unknown.available, 0);
  const specialist = capacity.find((bucket) => bucket.bucket === "specialist");
  assert.equal(specialist.total, 1);
  assert.equal(specialist.acted, 1);
  assert.equal(specialist.assigned, 0);
  assert.equal(specialist.available, 1);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.assigned, 0), 2);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.available, 0), 2);

  const poolCapacity = pools.computePoolCapacity(agents);
  const engineering = poolCapacity.find((pool) => pool.pool === "engineering");
  const qa = poolCapacity.find((pool) => pool.pool === "qa");
  assert.deepEqual(
    [engineering.available, engineering.running, engineering.assigned],
    [2, 1, 0],
  );
  assert.equal(qa.blocked, 1);
});

test("capacity keeps the directory and live dimensions separate (Dot HOLD on #797)", () => {
  const rosterCapacity = load("lib/roster-capacity.ts");
  const sentry = load("lib/sentry.ts");
  const schemas = load("lib/schemas.ts");
  const decisionsInbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
  const lively = load("lib/lively-home.ts", {
    "./failure-events": load("lib/failure-events.ts"),
    "./sentry": sentry,
    "./schemas": schemas,
    "./decisions-inbox": decisionsInbox,
  });
  const idle = {
    seats: 1,
    project: null,
    in_flight: false,
    status: "available",
    live_run: null,
    errored: false,
    last_event_at: null,
    recent_events: [],
  };
  const bucketOf = (capacity, bucket) => capacity.find((b) => b.bucket === bucket);

  // Available experienced — Dot's counterexample verbatim: one engineer,
  // status available, no live run, no in-flight work, last event Dec 20.
  // History says acted; right now she is AVAILABLE, and the allocation
  // readout must not claim all capacity is assigned.
  const experienced = [
    { ...idle, role: "engineer", last_event_at: "2026-12-20T09:00:00.000Z" },
  ];
  const capExp = bucketOf(
    rosterCapacity.buildRosterCapacity(experienced, lively.agentHasActivity),
    "delivery",
  );
  assert.equal(capExp.total, 1);
  assert.equal(capExp.acted, 1);
  assert.equal(capExp.dormant, 0);
  assert.equal(capExp.assigned, 0);
  assert.equal(capExp.available, 1);

  // Active historic: the same history, but work in flight right now —
  // assigned on the live dimension as well.
  const activeHistoric = [
    {
      ...idle,
      role: "engineer",
      in_flight: true,
      status: "running",
      last_event_at: "2026-12-20T09:00:00.000Z",
    },
  ];
  const capActive = bucketOf(
    rosterCapacity.buildRosterCapacity(activeHistoric, lively.agentHasActivity),
    "delivery",
  );
  assert.equal(capActive.acted, 1);
  assert.equal(capActive.assigned, 1);
  assert.equal(capActive.available, 0);

  // Never-acted placeholder with multiple seats: one member on the
  // directory dimension (seats are not members), dormant, and free —
  // in the neutral unknown bucket, NOT delivery (#797 r3, Dot r2: a
  // legal placeholder must not read as "delivery crew members
  // available" when the engineering pool is empty).
  const placeholder = [{ ...idle, role: "legal", seats: 4 }];
  const capPlaceholderDelivery = bucketOf(
    rosterCapacity.buildRosterCapacity(placeholder, lively.agentHasActivity),
    "delivery",
  );
  assert.equal(capPlaceholderDelivery.total, 0);
  assert.equal(capPlaceholderDelivery.available, 0);
  const capPlaceholder = bucketOf(
    rosterCapacity.buildRosterCapacity(placeholder, lively.agentHasActivity),
    "unknown",
  );
  assert.equal(capPlaceholder.total, 1);
  assert.equal(capPlaceholder.acted, 0);
  assert.equal(capPlaceholder.dormant, 1);
  assert.equal(capPlaceholder.assigned, 0);
  assert.equal(capPlaceholder.available, 1);
  assert.equal(rosterCapacity.countSeats(placeholder), 4);

  // Shared vs project: assignment is a live fact, independent of
  // history in both directions — a project member with no history is
  // assigned but dormant; a shared member with no history is neither.
  const sharedVsProject = [
    { ...idle, role: "engineer", project: "a" },
    { ...idle, role: "engineer", project: null },
  ];
  const capSvp = bucketOf(
    rosterCapacity.buildRosterCapacity(sharedVsProject, lively.agentHasActivity),
    "delivery",
  );
  assert.equal(capSvp.total, 2);
  assert.equal(capSvp.acted, 0);
  assert.equal(capSvp.dormant, 2);
  assert.equal(capSvp.assigned, 1);
  assert.equal(capSvp.available, 1);

  // Replay: capacity is a pure read of the rows as given — no clock —
  // so a snapshot rendered later yields the captured moment's numbers,
  // stale history included.
  const again = rosterCapacity.buildRosterCapacity(experienced, lively.agentHasActivity);
  assert.equal(
    JSON.stringify(again),
    JSON.stringify(rosterCapacity.buildRosterCapacity(experienced, lively.agentHasActivity)),
  );
});
