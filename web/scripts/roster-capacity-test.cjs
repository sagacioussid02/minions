/* eslint-disable @typescript-eslint/no-require-imports */
// Seat capacity (#791, corrected by the #797 HOLD): buildRosterCapacity
// counts SEATS split by CURRENT assignment. It is a different dimension
// from the crewCounts directory count (members split by recorded work)
// and must never be derived from it: an experienced engineer who is
// currently available is available, however old or rich their history.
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

const row = (over) => ({
  role: "engineer",
  seats: 1,
  project: null,
  in_flight: false,
  status: "available",
  live_run: null,
  errored: false,
  last_event_at: null,
  last_event: null,
  recent_events: [],
  ...over,
});
const bucket = (capacity, name) => capacity.find((b) => b.bucket === name);
const sums = (capacity) => ({
  total: capacity.reduce((n, b) => n + b.total, 0),
  assigned: capacity.reduce((n, b) => n + b.assigned, 0),
  available: capacity.reduce((n, b) => n + b.available, 0),
});

test("Dot's counterexample: an idle experienced engineer is available, not assigned", () => {
  // One engineer, status=available, no live run, no in-flight work,
  // last_event_at Dec 20 (nine days before the Dec 29 check).
  const agents = [
    row({ last_event_at: "2026-12-20T12:00:00.000Z", last_event: "crew_finished" }),
  ];
  // Directory dimension: the recorded work counts — acted = 1. Correct.
  assert.equal(lively.crewCounts(agents).acted, 1);
  assert.equal(lively.crewCounts(agents).dormant, 0);
  // Capacity dimension: currently available — assigned must be 0.
  const capacity = rosterCapacity.buildRosterCapacity(agents);
  assert.deepEqual(
    [bucket(capacity, "delivery").assigned, bucket(capacity, "delivery").available],
    [0, 1],
  );
  // And the actual Floor readout must offer the loan, not claim all
  // capacity is assigned.
  const items = rosterCapacity.buildAllocationRecommendations(agents, capacity);
  assert.ok(items.some((i) => i.includes("can be loaned") || i.includes("are available")));
  assert.ok(!items.some((i) => i.includes("All visible capacity")));
});

test("current assignment: in-flight, live run and non-available statuses assign; history does not", () => {
  const actedAt = "2026-12-14T17:00:00.000Z";
  const agents = [
    row({ role: "manager", project: "demo-site", last_event_at: actedAt }), // historic, available now
    row({ role: "engineer", seats: 2, last_event_at: null }), // never acted, available
    row({ role: "intern", in_flight: true, status: "running", last_event_at: actedAt }),
    row({ role: "qa_engineer", status: "blocked", last_event_at: actedAt }),
    row({ role: "engineer", project: "demo-site", live_run: { crew: "execute" }, status: "running" }),
  ];
  const capacity = rosterCapacity.buildRosterCapacity(agents);
  // Seats: 1 + 2 + 1 + 1 + 1 = 6 seats over 5 members.
  assert.deepEqual(sums(capacity), { total: 6, assigned: 3, available: 3 });
  assert.equal(rosterCapacity.countSeats(agents), 6);
  // Delivery: manager(avail) + engineer x2(avail) + intern(assigned) + live engineer(assigned)
  assert.deepEqual(
    [bucket(capacity, "delivery").total, bucket(capacity, "delivery").assigned, bucket(capacity, "delivery").available],
    [5, 2, 3],
  );
  assert.deepEqual(
    [bucket(capacity, "specialist").assigned, bucket(capacity, "specialist").available],
    [1, 0],
  );
  // The directory count on the same rows is a different answer to a
  // different question: 4 of 5 members have recorded work / live state.
  assert.equal(lively.crewCounts(agents).total, 5);
  assert.equal(lively.crewCounts(agents).acted, 4);
});

test("never-acted placeholder with multiple seats: seats are capacity, the member is dormant", () => {
  const agents = [row({ role: "legal", seats: 3 })];
  const capacity = rosterCapacity.buildRosterCapacity(agents);
  assert.deepEqual(sums(capacity), { total: 3, assigned: 0, available: 3 });
  // Directory: one member, dormant — not three dormant members.
  assert.deepEqual(
    (({ total, acted, dormant }) => [total, acted, dormant])(lively.crewCounts(agents)),
    [1, 0, 1],
  );
});

test("shared vs project: project membership alone does not assign an available agent", () => {
  const shared = row({ project: null });
  const projectSeat = row({ project: "demo-site" });
  const projectBusy = row({ project: "demo-site", status: "assigned" });
  for (const agent of [shared, projectSeat]) {
    assert.equal(rosterCapacity.agentIsCurrentlyAssigned(agent), false);
  }
  assert.equal(rosterCapacity.agentIsCurrentlyAssigned(projectBusy), true);
  const capacity = rosterCapacity.buildRosterCapacity([shared, projectSeat, projectBusy]);
  assert.deepEqual(
    [bucket(capacity, "delivery").assigned, bucket(capacity, "delivery").available],
    [1, 2],
  );
});

test("Replay time: capacity is a function of the snapshot rows, never of the wall clock or event age", () => {
  // The same experienced engineer, snapshotted at a Replay moment:
  // their Dec 20 event is history at any scrub position, and an old
  // event never ripens into a current assignment.
  const agents = [
    row({ last_event_at: "2026-12-20T12:00:00.000Z", last_event: "crew_finished" }),
    row({ role: "intern", status: "assigned", last_event_at: "2026-12-20T12:00:00.000Z" }),
  ];
  const first = rosterCapacity.buildRosterCapacity(agents);
  const second = rosterCapacity.buildRosterCapacity(agents);
  assert.deepEqual(
    JSON.parse(JSON.stringify(first)),
    JSON.parse(JSON.stringify(second)),
  );
  assert.deepEqual(sums(first), { total: 2, assigned: 1, available: 1 });
  // The readout names the loan target from the snapshot rows' own
  // activity (no project on these rows, so the generic wording).
  const items = rosterCapacity.buildAllocationRecommendations(agents, first);
  assert.ok(items[0].includes("1 delivery crew member are available") || items[0].includes("1 delivery crew member can be loaned"));
});

test("the readout's all-assigned sentence only fires when nothing is currently available", () => {
  const agents = [row({ status: "running", in_flight: true, last_event_at: "2026-12-29T12:00:00.000Z" })];
  const capacity = rosterCapacity.buildRosterCapacity(agents);
  const items = rosterCapacity.buildAllocationRecommendations(agents, capacity);
  assert.deepEqual(JSON.parse(JSON.stringify(items)), [
    "All visible capacity is currently assigned or monitoring active work.",
  ]);
});

test("pool capacity (status x seats) is unchanged by the directory/capacity split", () => {
  const actedAt = "2026-12-14T17:00:00.000Z";
  const agents = [
    { role: "manager", seats: 1, project: "demo-site", in_flight: false, status: "available", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
    { role: "engineer", seats: 2, project: null, in_flight: false, status: "available", live_run: null, errored: false, last_event_at: null, recent_events: [] },
    { role: "intern", seats: 1, project: null, in_flight: true, status: "running", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
    { role: "qa_engineer", seats: 1, project: null, in_flight: false, status: "blocked", live_run: null, errored: false, last_event_at: actedAt, recent_events: [] },
  ];
  const poolCapacity = pools.computePoolCapacity(agents);
  const engineering = poolCapacity.find((pool) => pool.pool === "engineering");
  const qa = poolCapacity.find((pool) => pool.pool === "qa");
  assert.deepEqual(
    [engineering.available, engineering.running, engineering.assigned],
    [2, 1, 0],
  );
  assert.equal(qa.blocked, 1);
});
