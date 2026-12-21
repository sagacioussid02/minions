/* eslint-disable @typescript-eslint/no-require-imports */
// team-presets task 3: the console roster is the team's seats (lib/team.ts
// mirrors src/minions/team/seats.py; tests/test_team_presets.py pins the same
// seats on the Python side), and activity shows under the seat doing the work.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, JSON, Math, Object, Map, Set,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const team = load("lib/team.ts", {
  "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") },
});
const roster = load("lib/roster.ts", { "./team": team });
const LEAN = team.teamFromPreset("lean");
const FULL = team.teamFromPreset("full");
const j = (v) => JSON.stringify(v);

test("Lean and Full are exactly the brief's seats", () => {
  assert.equal(
    team.seatsFor(LEAN, "p").map((s) => s.kind).join(","),
    "product_owner,principal_engineer,engineer,engineer,qa,auditor,security",
  );
  assert.equal(
    team.seatsFor(FULL, "p").map((s) => s.kind).join(","),
    "product_owner,principal_engineer,manager,engineer,engineer,engineer,qa,auditor,ui_healthchecker",
  );
  assert.equal(team.isAdjusted(LEAN), false);
  assert.equal(team.isAdjusted({ ...LEAN, engineers: 3 }), true);
});

test("a workspace of two Lean projects shows each shared seat once and no legacy layers", () => {
  const rows = roster.configuredAgentRoster(["a", "b"], { a: LEAN, b: LEAN });
  const keys = rows.map((r) => `${r.role}@${r.project ?? "shared"}:${r.seats}`);
  for (const k of [
    "product_owner@a:1", "principal_engineer@a:1", "engineer@a:2",
    "product_owner@b:1", "principal_engineer@b:1", "engineer@b:2",
    "qa_engineer@shared:1", "chief_auditor@shared:1", "security_champion@shared:1",
    "ceo@shared:1", "cto@shared:1",
  ]) assert.ok(keys.includes(k), k);
  assert.equal(keys.filter((k) => k.startsWith("qa_engineer@")).length, 1);
  for (const gone of ["manager@a:1", "tech_team_lead@a:1", "intern@shared", "code_auditor@shared:1", "cloud_devops@shared:1"]) {
    assert.ok(!keys.some((k) => k.startsWith(gone)), gone);
  }
});

test("projects without a team keep today's roster", () => {
  assert.equal(j(roster.configuredAgentRoster(["a"], {})), j(roster.configuredAgentRoster(["a"])));
  const mixed = roster.configuredAgentRoster(["a", "b"], { a: FULL });
  const keys = mixed.map((r) => `${r.role}@${r.project ?? "shared"}`);
  assert.ok(keys.includes("tech_team_lead@b"));
  assert.ok(keys.includes("manager@a"));
  assert.ok(!keys.includes("tech_team_lead@a"));
  assert.equal(keys.filter((k) => k === "qa_engineer@shared").length, 1);
  assert.equal(keys.filter((k) => k === "chief_auditor@shared").length, 1);
  assert.ok(keys.includes("ui_healthchecker@shared"));
});

test("activity shows under the seat that does the work", () => {
  const teams = { p: LEAN };
  assert.equal(j(team.seatTarget("cloud_devops", "p", teams)), j({ role: "principal_engineer", project: "p" }));
  assert.equal(j(team.seatTarget("code_auditor", "p", teams)), j({ role: "chief_auditor", project: null }));
  assert.equal(j(team.seatTarget("manager", "p", teams)), j({ role: "principal_engineer", project: "p" }));
  assert.equal(j(team.seatTarget("senior_engineer", "p", teams)), j({ role: "engineer", project: "p" }));
  assert.equal(j(team.seatTarget("cto", "p", teams)), j({ role: "cto", project: "p" }));
  // Full has no Security seat: the security pass is the PE's.
  assert.equal(j(team.seatTarget("security_champion", "p", { p: FULL })), j({ role: "principal_engineer", project: "p" }));
});

test("Site Sentry shows as the UI Healthchecker only when a team has that seat", () => {
  assert.equal(team.seatTarget("ui_healthchecker", "p", { p: LEAN }), null);
  assert.equal(j(team.seatTarget("ui_healthchecker", "p", { p: FULL })), j({ role: "ui_healthchecker", project: null }));
  assert.equal(team.seatKey("ui_healthchecker", "p", {}), null);
  const legacy = team.rowsOnSeats([{ role: "ui_healthchecker", project: "p", last_event_at: null, errored_recently: false }], {});
  assert.equal(legacy.length, 0);
});

test("rows for one seat merge: freshest wins, flags OR, spend adds, the seat's own name is kept", () => {
  const rows = [
    { role: "principal_engineer", project: "p", last_event_at: new Date("2026-12-01"), errored_recently: false, in_flight: false, cost_today_usd: 1, display_name: "Asha", last_event: "a" },
    { role: "cloud_devops", project: "p", last_event_at: new Date("2026-12-02"), errored_recently: true, in_flight: true, cost_today_usd: 2, display_name: "Dev", last_event: "b" },
  ];
  const [seat] = team.rowsOnSeats(rows, { p: LEAN });
  assert.equal(seat.role, "principal_engineer");
  assert.equal(seat.last_event, "b");
  assert.equal(seat.errored_recently, true);
  assert.equal(seat.in_flight, true);
  assert.equal(seat.cost_today_usd, 3);
  assert.equal(seat.display_name, "Asha");
});

test("the seat catalog matches the generated Python document", () => {
  const doc = require("../lib/generated/team-presets.json");
  assert.equal(team.SEAT_ORDER.join(","), Object.keys(doc.seats).join(","));
  assert.equal(team.ENGINEERS.max, 5);
  assert.equal(team.DEFAULT_PRESET, "lean");
});
