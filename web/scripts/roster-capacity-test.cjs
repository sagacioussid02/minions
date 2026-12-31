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

  const capacity = rosterCapacity.buildRosterCapacity(agents, lively.agentHasRecordedWork);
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
  // Live dimension (#797 r4): assigned = busy per the authoritative
  // status plus active evidence — NOT history, NOT project membership.
  // The intern (in flight, running) and the blocked QA engineer (her
  // status says busy; the pool rollup below counts her blocked too)
  // are assigned. The manager holds a pod seat — reserved — but her
  // status is resting, so she is available and NOT loanable. The
  // never-acted shared engineer is available and loanable.
  const delivery = capacity.find((bucket) => bucket.bucket === "delivery");
  assert.equal(delivery.total, 2);
  assert.equal(delivery.acted, 1);
  assert.equal(delivery.dormant, 1);
  assert.equal(delivery.assigned, 1);
  assert.equal(delivery.available, 1);
  assert.equal(delivery.reserved, 0);
  assert.equal(delivery.loanable, 1);
  // The manager is in no known pool: she lands in the neutral unknown
  // bucket (#797 r3), not delivery — acted and pod-reserved there, but
  // resting, so available; the unknown bucket is never loanable.
  const unknown = capacity.find((bucket) => bucket.bucket === "unknown");
  assert.equal(unknown.total, 1);
  assert.equal(unknown.acted, 1);
  assert.equal(unknown.assigned, 0);
  assert.equal(unknown.available, 1);
  assert.equal(unknown.reserved, 1);
  assert.equal(unknown.loanable, 0);
  const specialist = capacity.find((bucket) => bucket.bucket === "specialist");
  assert.equal(specialist.total, 1);
  assert.equal(specialist.acted, 1);
  assert.equal(specialist.assigned, 1);
  assert.equal(specialist.available, 0);
  assert.equal(specialist.reserved, 0);
  assert.equal(specialist.loanable, 0);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.assigned, 0), 2);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.available, 0), 2);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.reserved, 0), 1);
  assert.equal(capacity.reduce((total, bucket) => total + bucket.loanable, 0), 1);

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
    rosterCapacity.buildRosterCapacity(experienced, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capExp.total, 1);
  assert.equal(capExp.acted, 1);
  assert.equal(capExp.dormant, 0);
  assert.equal(capExp.assigned, 0);
  assert.equal(capExp.available, 1);
  assert.equal(capExp.reserved, 0);
  assert.equal(capExp.loanable, 1);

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
    rosterCapacity.buildRosterCapacity(activeHistoric, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capActive.acted, 1);
  assert.equal(capActive.assigned, 1);
  assert.equal(capActive.available, 0);
  assert.equal(capActive.loanable, 0);

  // Never-acted placeholder with multiple seats: one member on the
  // directory dimension (seats are not members), dormant, and free —
  // in the neutral unknown bucket, NOT delivery (#797 r3, Dot r2: a
  // legal placeholder must not read as "delivery crew members
  // available" when the engineering pool is empty).
  const placeholder = [{ ...idle, role: "legal", seats: 4 }];
  const capPlaceholderDelivery = bucketOf(
    rosterCapacity.buildRosterCapacity(placeholder, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capPlaceholderDelivery.total, 0);
  assert.equal(capPlaceholderDelivery.available, 0);
  const capPlaceholder = bucketOf(
    rosterCapacity.buildRosterCapacity(placeholder, lively.agentHasRecordedWork),
    "unknown",
  );
  assert.equal(capPlaceholder.total, 1);
  assert.equal(capPlaceholder.acted, 0);
  assert.equal(capPlaceholder.dormant, 1);
  assert.equal(capPlaceholder.assigned, 0);
  assert.equal(capPlaceholder.available, 1);
  // Free and shared, but the unknown bucket is not a loanable pool:
  // the readout must never offer the placeholder as a loan either.
  assert.equal(capPlaceholder.loanable, 0);
  assert.equal(rosterCapacity.countSeats(placeholder), 4);

  // Shared vs project (#797 r4): project membership is a RESERVATION,
  // not current assignment — availability follows the authoritative
  // status in both directions. A project member with no history and a
  // resting status is available but reserved (never loanable) and
  // dormant; a shared member with the same status is available and
  // loanable. (Rounds 1–3 counted the project row itself as assigned,
  // which is what let the bench disagree with the status pool rollup.)
  const sharedVsProject = [
    { ...idle, role: "engineer", project: "a" },
    { ...idle, role: "engineer", project: null },
  ];
  const capSvp = bucketOf(
    rosterCapacity.buildRosterCapacity(sharedVsProject, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capSvp.total, 2);
  assert.equal(capSvp.acted, 0);
  assert.equal(capSvp.dormant, 2);
  assert.equal(capSvp.assigned, 0);
  assert.equal(capSvp.available, 2);
  assert.equal(capSvp.reserved, 1);
  assert.equal(capSvp.loanable, 1);

  // Replay: capacity is a pure read of the rows as given — no clock —
  // so a snapshot rendered later yields the captured moment's numbers,
  // stale history included.
  const again = rosterCapacity.buildRosterCapacity(experienced, lively.agentHasRecordedWork);
  assert.equal(
    JSON.stringify(again),
    JSON.stringify(rosterCapacity.buildRosterCapacity(experienced, lively.agentHasRecordedWork)),
  );
});

test("bench availability agrees with the status pool rollup, member by member (Dot r3 HOLD on #797)", () => {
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
  const poolOf = (rows, pool) => pools.computePoolCapacity(rows).find((p) => p.pool === pool);

  // Dot's probe, verbatim shape: a valid shared engineer whose
  // authoritative status is assigned / reviewing / blocked — derived
  // server-side from standup / PR / question evidence — with
  // project=null and in_flight=false. The bench used to render her
  // "0/1 assigned, 1 available" and recommend a loan while the
  // engineering pool said "0/1 available, 1 <status>". Both surfaces
  // now read the same status: busy everywhere, loanable nowhere.
  for (const status of ["assigned", "reviewing", "blocked", "running"]) {
    const rows = [{ ...idle, role: "engineer", status }];
    const delivery = bucketOf(
      rosterCapacity.buildRosterCapacity(rows, lively.agentHasRecordedWork),
      "delivery",
    );
    assert.equal(delivery.assigned, 1, status);
    assert.equal(delivery.available, 0, status);
    assert.equal(delivery.loanable, 0, status);
    const engineering = poolOf(rows, "engineering");
    assert.equal(engineering.available, 0, status);
    assert.equal(engineering[status], 1, status);
  }

  // Active evidence agrees too: a live run record makes the member
  // busy even before the status catches up.
  const running = [
    {
      ...idle,
      role: "engineer",
      live_run: { started_at: "2026-12-20T09:00:00.000Z" },
    },
  ];
  const capRun = bucketOf(
    rosterCapacity.buildRosterCapacity(running, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capRun.assigned, 1);
  assert.equal(capRun.available, 0);
  assert.equal(capRun.loanable, 0);

  // The mirror image: a pod member whose status is resting. The pool
  // counts her available and so does the bench — but she holds a pod
  // seat, so she is RESERVED and the readout may not loan her. The
  // distinction lives in the labels, not in a second availability
  // answer.
  const pod = [{ ...idle, role: "engineer", project: "a" }];
  const capPod = bucketOf(
    rosterCapacity.buildRosterCapacity(pod, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capPod.assigned, 0);
  assert.equal(capPod.available, 1);
  assert.equal(capPod.reserved, 1);
  assert.equal(capPod.loanable, 0);
  assert.equal(poolOf(pod, "engineering").available, 1);

  // The only loanable shape: free, shared, in a loanable pool.
  const shared = [{ ...idle, role: "engineer", project: null }];
  const capShared = bucketOf(
    rosterCapacity.buildRosterCapacity(shared, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(capShared.available, 1);
  assert.equal(capShared.reserved, 0);
  assert.equal(capShared.loanable, 1);
});

test("capacity and loans ignore reordered SSE: polled snapshot alone decides (Dot r4 HOLD on #797)", () => {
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
  const bucketOf = (capacity, bucket) => capacity.find((b) => b.bucket === bucket);
  const poolOf = (rows, pool) => pools.computePoolCapacity(rows).find((p) => p.pool === pool);

  // Dot's r4 reordered-snapshot scenario, verbatim timing: the server
  // observed the engineer AVAILABLE at t100 (SSE snapshot); a newer
  // poll observed her RUNNING at t200 and was received at t220; the
  // delayed/buffered old SSE frame only arrives at t240. The feed
  // stamps receipt (t240), so the r4 receipt-time fence cannot prove
  // the frame stale — and indeed the overlay (display) DOES flip her
  // to available. That is exactly why capacity must not read it.
  const polled = [{
    id: "eng-1",
    seats: 1,
    role: "engineer",
    project: null,
    in_flight: true,
    status: "running",
    live_run: { started_at: "2026-12-30T00:00:00.000Z" },
    errored: false,
    last_event_at: "2026-12-30T00:00:00.000Z",
    recent_events: [{}],
  }];
  const delayedPatch = new Map([["eng-1", {
    status: "available",
    detail: null,
    in_flight: false,
    observedAt: 240,
  }]]);
  const overlaid = lively.applyPresenceOverlay(polled, delayedPatch, 220);
  assert.equal(overlaid[0].status, "available"); // display is provisional — it flips
  assert.equal(overlaid[0].live_run, null);

  // Capacity, pools and loans are computed from the polled rows alone
  // (Floor.tsx, #797 r5): the working engineer stays assigned, the
  // pool agrees, and no loan is offered — whatever the overlay says.
  const cap = bucketOf(
    rosterCapacity.buildRosterCapacity(polled, lively.agentHasRecordedWork),
    "delivery",
  );
  assert.equal(cap.assigned, 1);
  assert.equal(cap.available, 0);
  assert.equal(cap.loanable, 0);
  assert.equal(poolOf(polled, "engineering").running, 1);
  assert.equal(poolOf(polled, "engineering").available, 0);

  // Source pin: Floor must keep feeding the polled snapshot — never
  // the overlaid rows — to all three capacity consumers.
  const floor = fs.readFileSync(path.join(root, "components/floor/Floor.tsx"), "utf8");
  assert.match(floor, /buildRosterCapacity\(data\.agents/);
  assert.match(floor, /computePoolCapacity\(data\.agents\)/);
  assert.match(floor, /buildAllocationRecommendations\(data\.agents/);
  assert.doesNotMatch(floor, /buildRosterCapacity\(agents/);
  assert.doesNotMatch(floor, /computePoolCapacity\(agents\)/);
});
