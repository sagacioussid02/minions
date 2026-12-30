/* eslint-disable @typescript-eslint/no-require-imports */
// #791: HQ showed three different crew totals for one tenant — the Home
// strip counted people after person-grouping (with its own "crew"
// rule), the Roster counted directory rows, and the Floor / Replay
// bench counted seats. One DIRECTORY definition now: the directory
// rows are the population, acted = recorded work (agentHasActivity),
// and every surface renders its directory numbers from crewCounts /
// that predicate. #797 HOLD (Dot): seat capacity is a DIFFERENT,
// explicitly labelled dimension — seats split by CURRENT assignment —
// and must not be derived from the directory predicate; the first fix
// conflated them and reported an idle experienced engineer as
// assigned. This test pins the directory agreement, the capacity
// separation, and the component wiring.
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

test("bench seat capacity is a separate dimension from the directory count (#797 HOLD)", () => {
  const capacity = rosterCapacity.buildRosterCapacity(TENANT);
  const counts = lively.crewCounts(TENANT);
  // Seat totals: the fixture holds 8 seats but 6 members — capacity
  // sums SEATS, the directory sums MEMBERS, and neither is the other.
  assert.equal(rosterCapacity.countSeats(TENANT), 8);
  assert.equal(capacity.reduce((n, b) => n + b.total, 0), 8);
  assert.notEqual(capacity.reduce((n, b) => n + b.total, 0), counts.total);
  // Assigned = CURRENT assignment only: Vera@a is reviewing (1 seat).
  // Noor and Quinn have recorded work but status "available", so their
  // seats are available now — history is not assignment.
  assert.equal(capacity.reduce((n, b) => n + b.assigned, 0), 1);
  assert.equal(capacity.reduce((n, b) => n + b.available, 0), 7);
  assert.notEqual(capacity.reduce((n, b) => n + b.assigned, 0), counts.acted);
  assert.notEqual(capacity.reduce((n, b) => n + b.available, 0), counts.dormant);
});

test("the 'show everyone' label counts what the click reveals, not dormant rows (#797 HOLD)", () => {
  // Dot's mixed-person counterexample: Vera has one acted row and
  // three dormant rows; Lex is wholly dormant. The directory dormant
  // total is 4, but the click reveals ONE chip (Lex) standing for ONE
  // member row — Vera's dormant rows already ride inside her chip.
  const mixed = [
    row({ id: "engineer@a", display_name: "Vera", project: "a", status: "reviewing", last_event_at: AT, last_event: "pr_opened" }),
    row({ id: "engineer@b", display_name: "Vera", project: "b" }),
    row({ id: "engineer@c", display_name: "Vera", project: "c" }),
    row({ id: "engineer@d", display_name: "Vera", project: "d" }),
    row({ id: "legal@shared", display_name: "Lex", role: "legal", project: null }),
  ];
  assert.equal(lively.crewCounts(mixed).dormant, 4);
  const entries = lively.groupPresenceByPerson(lively.presenceStrip(mixed));
  const reveal = lively.dormantRevealCounts(entries, mixed);
  assert.equal(reveal.people, 1);
  assert.equal(reveal.memberRows, 1);
  // A wholly-dormant person with folded rows reveals all of them.
  const tenantEntries = lively.groupPresenceByPerson(lively.presenceStrip(TENANT));
  const tenantReveal = lively.dormantRevealCounts(tenantEntries, TENANT);
  assert.equal(tenantReveal.people, 2); // Lex, Pat
  assert.equal(tenantReveal.memberRows, 2); // one row each; Vera@b rides in Vera's chip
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

test("the surfaces render the shared computation, not a private recount", () => {
  const strip = fs.readFileSync(
    path.join(__dirname, "../components/home/PresenceStrip.tsx"),
    "utf8",
  );
  assert.ok(strip.includes("splitCrewByRecordedWork(entries, agents)"));
  assert.ok(strip.includes("dormantRevealCounts(entries, agents)"), "toggle label counts what the click reveals");
  assert.ok(strip.includes("`Show all ${shown.length} crew`"), "expand label counts the chips it shows");
  assert.ok(strip.includes("member row"), "the +N is labelled as member rows");
  assert.ok(!strip.includes("counts.dormant"), "the toggle must not label revealed people with the directory dormant total");
  assert.ok(!strip.includes("splitPresence"), "the old strip split is gone");

  const roster = fs.readFileSync(
    path.join(__dirname, "../components/roster/RosterGrid.tsx"),
    "utf8",
  );
  assert.ok(roster.includes("crewCounts(data)"), "roster total comes from crewCounts");
  assert.ok(roster.includes("crewCounts(filtered)"), "roster dormant comes from crewCounts");
  assert.ok(!roster.includes("of {data.length}"), "no raw row-length headline");

  const floor = fs.readFileSync(
    path.join(__dirname, "../components/floor/Floor.tsx"),
    "utf8",
  );
  assert.ok(
    floor.includes("buildRosterCapacity(agents)"),
    "bench capacity is seat capacity by current assignment, no directory predicate",
  );
  assert.ok(!floor.includes("agentHasActivity"), "Floor capacity must not derive from recorded work");
  assert.ok(floor.includes("crewCounts(agents)"), "Floor directory line comes from crewCounts");
  assert.ok(
    floor.includes("buildAllocationRecommendations(agents, capacity)"),
    "allocation readout derives from current seat capacity",
  );
});
