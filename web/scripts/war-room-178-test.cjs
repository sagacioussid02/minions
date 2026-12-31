/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #178 chunk 1: War Room mode — validate a declaration, show the live
// war room on every console page, tenant-scoped. (Chunk 5 removed the
// feature flag it started behind.)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const { renderToStaticMarkup } = require("react-dom/server");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    crypto: { randomUUID: () => "00000000-0000-4000-8000-000000000000" },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const wr = load("lib/war-room.ts");
const Stub = () => null;
const banner = load("components/war-room/WarRoomBanner.tsx", {
  "@/lib/war-room": wr,
  "./EndWarRoomButton": { EndWarRoomButton: Stub },
});

const PROJECTS = ["demo-site", "docs-site"];

test("War Room mode is no longer behind a flag (chunk 5)", () => {
  assert.equal(wr.warRoomEnabled, undefined);
  for (const f of [
    "components/war-room/WarRoomSlot.tsx",
    "app/hq/crew/page.tsx",
    "app/api/war-room/route.ts",
    "app/api/war-room/end/route.ts",
  ]) {
    assert.doesNotMatch(read(f), /warRoomEnabled|MINIONS_WAR_ROOM\b/);
  }
});

test("a valid declaration is normalised; hours default to 48", () => {
  const r = wr.validateDeclare({ project: "demo-site", outcome: "  Checkout\n works  " }, PROJECTS);
  assert.equal(r.ok, true);
  assert.equal(r.value.outcome, "Checkout works");
  assert.equal(r.value.hours, 48);
});

test("bad declarations are refused with a reason", () => {
  const bad = [
    [null, /JSON object/],
    [{ project: "someone-elses", outcome: "x" }, /one of your projects/],
    [{ project: "demo-site", outcome: "   " }, /outcome is required/],
    [{ project: "demo-site", outcome: "x".repeat(201) }, /at most 200/],
    [{ project: "demo-site", outcome: "x", hours: 12 }, /hours must be one of 24, 48, 72, 168/],
    [{ project: "demo-site", outcome: "x", hours: "48" }, /hours must be one of/],
  ];
  for (const [body, re] of bad) {
    const r = wr.validateDeclare(body, PROJECTS);
    assert.equal(r.ok, false, JSON.stringify(body));
    assert.match(r.error, re);
  }
});

test("time left reads in hours and minutes, and says when the box ran out", () => {
  const now = new Date("2026-12-14T12:00:00Z");
  assert.equal(wr.timeLeft("2026-12-16T00:12:00Z", now), "36h 12m left");
  assert.equal(wr.timeLeft("2026-12-14T12:12:30Z", now), "12m left");
  assert.equal(wr.timeLeft("2026-12-14T12:00:20Z", now), "under a minute left");
  assert.equal(wr.timeLeft("2026-12-14T11:00:00Z", now), "time box ran out");
});

test("the banner shows outcome, project and time left, and nothing without a room", () => {
  const room = {
    id: "r1",
    project: "demo-site",
    outcome: "Checkout works on mobile Safari",
    ends_at: "2026-12-15T12:00:00.000Z",
    created_at: "2026-12-13T12:00:00.000Z",
    declared_by: "owner",
  };
  const html = renderToStaticMarkup(banner.WarRoomBanner({ room, now: new Date("2026-12-14T12:00:00Z") }));
  assert.match(html, /War room/);
  assert.match(html, /Checkout works on mobile Safari/);
  assert.match(html, /demo-site · 24h 0m left/);
  assert.equal(banner.WarRoomBanner({ room: null }), null);
});

test("unique violations are recognised as a conflict", () => {
  assert.equal(wr.isUniqueViolation({ code: "23505" }), true);
  assert.equal(wr.isUniqueViolation(new Error("boom")), false);
});

test("every war_rooms query is tenant-filtered and the table is a scoped table", () => {
  assert.match(read("scripts/check-tenant-scoping.mjs"), /"war_rooms"/);
  const src = read("lib/war-room.ts");
  const queries = src.split(/db`/).slice(1);
  assert.ok(queries.length >= 5);
  for (const q of queries) assert.match(q.split("`")[0], /tenant_id/);
});

test("the banner sits under the header on /hq and /admin; the form is on Crew; routes are tenant-scoped", () => {
  for (const f of ["app/hq/layout.tsx", "app/admin/layout.tsx"]) {
    assert.match(read(f), /<WarRoomSlot tenantId=\{tenant\.tenant_id\} \/>/);
  }
  assert.match(read("components/war-room/WarRoomSlot.tsx"), /if \(!room\) return null/);
  assert.match(read("app/hq/crew/page.tsx"), /<DeclareWarRoomForm projects=/);
  for (const f of ["app/api/war-room/route.ts", "app/api/war-room/end/route.ts"]) {
    const s = read(f);
    assert.match(s, /getCurrentTenant\(\)/);
  }
});

test("chunk 3: the jobs panel names war-room re-plans", () => {
  assert.match(read("components/crew/JobsPanel.tsx"), /war_room_replan: "War room re-plan"/);
});
