/* eslint-disable @typescript-eslint/no-require-imports */
// #791: HQ showed three different crew totals for one tenant — the Home
// strip counted people after person-grouping (with its own "crew"
// rule), the Roster counted directory rows, and the Floor / Replay
// bench counted seats. One definition now: the directory rows are the
// population, acted = recorded work (agentHasRecordedWork), and every
// surface renders crewCounts / that predicate. This test pins the three
// surfaces to the same numbers on one fixture tenant, and pins the
// component wiring so no surface grows a private recount again.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sentry = load("lib/sentry.ts");
const schemas = load("lib/schemas.ts");
const decisionsInbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const lively = load("lib/lively-home.ts", {
  "./failure-events": load("lib/failure-events.ts"),
  "./sentry": sentry,
  "./schemas": schemas,
  "./decisions-inbox": decisionsInbox,
});
const rosterCapacity = load("lib/roster-capacity.ts");

const AT = "2026-12-29T16:00:00.000Z";
const row = (over) => ({
  id: "agent@x",
  display_name: "Agent",
  role: "engineer",
  project: "a",
  seats: 1,
  status: "available",
  in_flight: false,
  live_run: null,
  errored: false,
  last_event_at: null,
  last_event: null,
  recent_events: [],
  ...over,
});

// One fixture tenant exercising every divergence the sweep found:
// a person with rows in two projects (one acted, one dormant), an idle
// shared-bench member WITH recorded work (the old strip filed them
// under "others" while the Roster counted the row active), a
// never-active placeholder, and a multi-seat row (seats are not people).
const TENANT = [
  row({ id: "engineer@a", display_name: "Vera", project: "a", status: "reviewing", last_event_at: AT, last_event: "pr_opened" }),
  row({ id: "engineer@b", display_name: "Vera", project: "b" }),
  row({ id: "manager@a", display_name: "Noor", role: "manager", project: "a", last_event_at: AT, last_event: "scrum_created" }),
  row({ id: "legal@shared", display_name: "Lex", role: "legal", project: null }),
  row({ id: "engineer@shared", display_name: "Pat", project: null, seats: 3 }),
  row({ id: "qa_engineer@shared", display_name: "Quinn", role: "qa_engineer", project: null, last_event_at: AT, last_event: "crew_checkin" }),
];

test("the one crew count: directory rows, acted = recorded work", () => {
  const counts = lively.crewCounts(TENANT);
  assert.equal(counts.total, 6); // rows — Pat's 3 seats are one member
  assert.equal(counts.acted, 3); // Vera@a, Noor, Quinn
  assert.equal(counts.dormant, 3); // Vera@b, Lex, Pat
});

test("the Roster split is the same count", () => {
  const { active, dormant } = lively.splitRoster(TENANT);
  const counts = lively.crewCounts(TENANT);
  assert.equal(active.length, counts.acted);
  assert.equal(dormant.length, counts.dormant);
  assert.equal(active.length + dormant.length, counts.total);
});

test("the bench buckets sum to the same count", () => {
  const capacity = rosterCapacity.buildRosterCapacity(TENANT, lively.agentHasRecordedWork);
  const counts = lively.crewCounts(TENANT);
  assert.equal(
    capacity.reduce((n, b) => n + b.total, 0),
    counts.total,
    "bucket totals must sum to the directory count, not the seat count",
  );
  // Directory dimension: the history split sums to the shared count.
  assert.equal(capacity.reduce((n, b) => n + b.acted, 0), counts.acted);
  assert.equal(capacity.reduce((n, b) => n + b.dormant, 0), counts.dormant);
  // Live dimension (#797 r4): assigned = busy per the authoritative
  // status plus active evidence — a DIFFERENT split of the same
  // totals. Only Vera@a (reviewing) is busy. The dormant project rows
  // (Vera@b, Noor) are available but RESERVED to their pods; the free
  // shared members of the loanable pools (Pat, Quinn) are loanable;
  // Lex is free and shared but unpooled — never loanable.
  assert.equal(capacity.reduce((n, b) => n + b.assigned, 0), 1);
  assert.equal(capacity.reduce((n, b) => n + b.available, 0), 5);
  assert.equal(capacity.reduce((n, b) => n + b.reserved, 0), 3);
  assert.equal(capacity.reduce((n, b) => n + b.loanable, 0), 2);
  const delivery = capacity.find((b) => b.bucket === "delivery");
  assert.equal(delivery.total, 3);
  assert.equal(delivery.acted, 1); // Vera@a
  assert.equal(delivery.dormant, 2); // Vera@b, Pat
  assert.equal(delivery.assigned, 1); // Vera@a — reviewing right now
  assert.equal(delivery.available, 2); // Vera@b, Pat
  assert.equal(delivery.reserved, 2); // Vera@a, Vera@b — pod seats
  assert.equal(delivery.loanable, 1); // Pat
  // Roles in no known pool (Noor the manager, Lex the legal
  // placeholder) land in the neutral unknown bucket, NOT delivery
  // (#797 r3): their counts still sum into the shared totals above,
  // but they are never delivery capacity.
  const unknown = capacity.find((b) => b.bucket === "unknown");
  assert.equal(unknown.total, 2);
  assert.equal(unknown.acted, 1); // Noor
  assert.equal(unknown.dormant, 1); // Lex
  assert.equal(unknown.assigned, 0);
  assert.equal(unknown.available, 2); // Noor, Lex
  assert.equal(unknown.reserved, 1); // Noor — pod seat
  assert.equal(unknown.loanable, 0); // unpooled roles are never loanable
  const specialist = capacity.find((b) => b.bucket === "specialist");
  assert.equal(specialist.total, 1);
  assert.equal(specialist.acted, 1); // Quinn
  assert.equal(specialist.assigned, 0);
  assert.equal(specialist.available, 1); // acted, but free right now
  assert.equal(specialist.loanable, 1); // free, shared, loanable pool
  // The seat trap, pinned: the fixture holds 8 seats but 6 members.
  assert.equal(rosterCapacity.countSeats(TENANT), 8);
});

test("the Home strip split files people by the same definition", () => {
  const entries = lively.groupPresenceByPerson(lively.presenceStrip(TENANT));
  const { crew, others } = lively.splitCrewByRecordedWork(entries, TENANT);
  // People, folded: Vera is one chip even though only one of her rows
  // acted; Quinn — idle, shared, but with recorded work — is crew, the
  // case the old split disagreed with the Roster about.
  // Joined strings: the entries are built inside the vm realm, so
  // deepEqual would trip on the foreign Array prototype.
  assert.equal(crew.map((e) => e.name).sort().join(","), "Noor,Quinn,Vera");
  assert.equal(others.map((e) => e.name).sort().join(","), "Lex,Pat");
  // Every directory member is represented exactly once across the
  // chips (each folded instance rides as alsoCount), so the directory
  // total the buttons print is the members the chips stand for.
  const represented = entries.reduce((n, e) => n + 1 + e.alsoCount, 0);
  assert.equal(represented, lively.crewCounts(TENANT).total);
});

test("the show-everyone label's two numbers: dormant member rows vs people revealed", () => {
  // Dot's fixture from the #797 HOLD: one person with an acted row and
  // three dormant rows, plus one wholly dormant person. The member-row
  // count (4) and the people the click reveals (1) are different
  // numbers; the label must carry both, each labelled.
  const agents = [
    row({ id: "engineer@a", display_name: "Vera", project: "a", status: "reviewing", last_event_at: AT, last_event: "pr_opened" }),
    row({ id: "engineer@b", display_name: "Vera", project: "b" }),
    row({ id: "engineer@c", display_name: "Vera", project: "c" }),
    row({ id: "engineer@shared", display_name: "Vera", project: null }),
    row({ id: "legal@shared", display_name: "Lex", role: "legal", project: null }),
  ];
  const counts = lively.crewCounts(agents);
  assert.equal(counts.total, 5);
  assert.equal(counts.acted, 1);
  assert.equal(counts.dormant, 4); // the member rows the label cites
  const entries = lively.groupPresenceByPerson(lively.presenceStrip(agents));
  const { crew, others } = lively.splitCrewByRecordedWork(entries, agents);
  assert.equal(crew.map((e) => e.name).join(","), "Vera");
  assert.equal(others.map((e) => e.name).join(","), "Lex");
  assert.equal(others.length, 1); // the people the click reveals
});

test("Dot r5: a first SSE assignment between polls mints no recorded work (#797 r6)", () => {
  // One never-acted shared engineer, polled idle. A genuine first
  // assigned SSE frame lands before the next poll.
  const polled = [
    row({ id: "engineer@shared", display_name: "Pat", project: null }),
  ];
  const patches = new Map([
    ["engineer@shared", { status: "assigned", detail: "Fix CI", in_flight: false }],
  ]);
  const overlaid = lively.applyPresenceOverlay(polled, patches);
  // The provisional card DOES say assigned — that is the live signal.
  assert.equal(overlaid[0].status, "assigned");
  // But recorded work is history: on the polled snapshot every surface
  // agrees the member has not acted yet. (The old predicate counted
  // status != available as activity, so Home/Roster said 1 of 1 while
  // the Floor bench said 0 with recorded work.)
  assert.equal(lively.agentHasRecordedWork(overlaid[0]), false);
  assert.equal(lively.crewCounts(polled).acted, 0);
  assert.equal(lively.crewCounts(polled).dormant, 1);
  const capacity = rosterCapacity.buildRosterCapacity(polled, lively.agentHasRecordedWork);
  assert.equal(capacity.reduce((n, b) => n + b.acted, 0), 0);
  assert.equal(capacity.reduce((n, b) => n + b.dormant, 0), 1);
  // And the converse frame: a polled running member with recorded
  // work, then a delayed available patch — the card may say available
  // (provisional), the polled history still counts the work.
  const polledBusy = [
    row({ id: "engineer@shared", display_name: "Pat", project: null, status: "running", in_flight: true, last_event_at: AT, last_event: "crew_started" }),
  ];
  const stale = new Map([
    ["engineer@shared", { status: "available", detail: null, in_flight: false }],
  ]);
  const overlaidBusy = lively.applyPresenceOverlay(polledBusy, stale);
  assert.equal(overlaidBusy[0].status, "available");
  assert.equal(lively.crewCounts(polledBusy).acted, 1);
});

test("the surfaces render the shared computation, not a private recount", () => {
  const strip = fs.readFileSync(
    path.join(__dirname, "../components/home/PresenceStrip.tsx"),
    "utf8",
  );
  assert.ok(strip.includes("crewCounts(data.agents)"), "strip counts come from crewCounts over the POLLED snapshot alone (#797 r6: the overlay is provisional display, never a count input)");
  assert.ok(strip.includes("applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt)"), "strip rows come from the shared overlay merge, fenced by the poll's fetch time");
  assert.ok(strip.includes("splitCrewByRecordedWork(entries, data.agents)"), "strip split files people by the polled rows' recorded work");
  assert.ok(strip.includes("`Show all ${everyone ? counts.total : counts.acted} crew`"));
  assert.ok(
    strip.includes("`Show everyone (+${counts.dormant} members · ${others.length}"),
    "the toggle labels member rows and revealed people as separate counts",
  );
  assert.ok(!strip.includes("splitPresence"), "the old strip split is gone");

  const roster = fs.readFileSync(
    path.join(__dirname, "../components/roster/RosterGrid.tsx"),
    "utf8",
  );
  // Roster counts read the POLLED snapshot alone (#797 r6, Dot r5
  // HOLD — supersedes the r3 overlay-counts pin): the overlay is
  // provisional display for the cards; the headline counts and the
  // acted/dormant split read the same polled history as Home/Floor.
  assert.ok(roster.includes("crewCounts(data)"), "roster total comes from crewCounts over the polled rows");
  assert.ok(roster.includes("crewCounts(filteredPolled)"), "roster filtered counts come from crewCounts over the polled rows");
  assert.ok(roster.includes("last refreshed"), "roster labels its counts as the last refreshed snapshot");
  assert.ok(roster.includes("applyPresenceOverlay(data, presence.byId, dataUpdatedAt)"), "roster rows come from the shared overlay merge, fenced by the poll's fetch time");
  assert.ok(!roster.includes("of {data.length}"), "no raw row-length headline");

  const floor = fs.readFileSync(
    path.join(__dirname, "../components/floor/Floor.tsx"),
    "utf8",
  );
  assert.ok(
    floor.includes("buildRosterCapacity(data.agents, agentHasRecordedWork)"),
    "bench capacity uses the shared recorded-work predicate over the polled snapshot alone (#797 r5/r6: SSE overlay is provisional display, never a loan or history input)",
  );
  assert.ok(
    floor.includes("applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt)"),
    "floor rows come from the shared overlay merge, fenced by the poll's fetch time",
  );
  assert.ok(
    floor.includes("members.filter((agent) => agent.project || agent.in_flight)"),
    "project tile seats use the pod occupancy predicate (project or in-flight)",
  );
  assert.ok(floor.includes("available now"), "bench labels the live dimension as now");
  assert.ok(floor.includes("last refreshed snapshot"), "bench labels its counts as the last refreshed snapshot (#797 r6)");
  assert.ok(floor.includes("live signal · provisional"), "floor cards label their status as a provisional live signal (#797 r6)");
  assert.ok(
    floor.includes("loanable") && floor.includes("pod-reserved"),
    "bench labels loanable seats apart from pod-reserved seats (#797 r4)",
  );
  assert.ok(
    floor.includes("reserved to their project pods"),
    "the readout never offers a pod-reserved member as a loan",
  );
  assert.ok(
    floor.includes("with recorded work"),
    "bench labels the directory dimension as history",
  );
});
