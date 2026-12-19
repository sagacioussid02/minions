/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #178 chunk 2: War-room priority labels — P0/P1/P2 chips on sprint
// cards (plan items and tasks) and open P0/P1 counts on the banner.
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
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const wr = load("lib/war-room.ts");
const schemas = load("lib/schemas.ts");
const chip = load("components/war-room/WarRoomChip.tsx");
const banner = load("components/war-room/WarRoomBanner.tsx", {
  "@/lib/war-room": wr,
  "./EndWarRoomButton": { EndWarRoomButton: () => null },
});

test("a task's label is read from its payload; anything else is no label", () => {
  assert.equal(wr.warRoomPriorityOf({ war_room_priority: "p0" }), "p0");
  assert.equal(wr.warRoomPriorityOf({ war_room_priority: "P0" }), null);
  assert.equal(wr.warRoomPriorityOf({}), null);
  assert.equal(wr.warRoomPriorityOf(null), null);
});

test("plan items parse their label, and an unknown one never breaks the board", () => {
  const parse = (extra) => schemas.PlanItemSchema.parse({ title: "t", ...extra }).war_room_priority;
  assert.equal(parse({ war_room_priority: "p1" }), "p1");
  assert.equal(parse({}), null);
  assert.equal(parse({ war_room_priority: null }), null);
  assert.equal(parse({ war_room_priority: "urgent" }), null);
});

test("the chip says P0/P1/P2 and renders nothing without a label", () => {
  const html = renderToStaticMarkup(chip.WarRoomChip({ priority: "p0" }));
  assert.match(html, />p0</);
  assert.match(html, /delivers the declared outcome/);
  assert.equal(chip.WarRoomChip({ priority: null }), null);
});

test("the banner counts open P0/P1 work", () => {
  assert.equal(wr.describeCounts({ p0: 2, p1: 1 }), "2 P0 · 1 P1 open");
  assert.equal(wr.describeCounts({ p0: 0, p1: 3 }), "3 P1 open");
  assert.equal(wr.describeCounts({ p0: 0, p1: 0 }), "no P0/P1 work open");
  assert.equal(wr.describeCounts(null), null);
  const room = {
    id: "r1",
    project: "demo-site",
    outcome: "Checkout works on mobile Safari",
    ends_at: "2026-12-15T12:00:00.000Z",
    created_at: "2026-12-13T12:00:00.000Z",
    declared_by: "owner",
  };
  const html = renderToStaticMarkup(
    banner.WarRoomBanner({ room, counts: { p0: 2, p1: 1 }, now: new Date("2026-12-14T12:00:00Z") }),
  );
  assert.match(html, /demo-site · 24h 0m left · 2 P0 · 1 P1 open/);
});

test("the counts query is scoped to the tenant and the war room, open work only", () => {
  const src = read("lib/war-room.ts");
  const q = src.slice(src.indexOf("export async function warRoomCounts"));
  const sqlText = q.slice(q.indexOf("db`") + 3, q.indexOf("`", q.indexOf("db`") + 3));
  assert.match(sqlText, /tenant_id = \$\{tenantId\}/);
  assert.match(sqlText, /payload->>'war_room_id' = \$\{roomId\}/);
  assert.match(sqlText, /status NOT IN \('done', 'cancelled'\)/);
});

test("both sprint card kinds show the chip; the banner slot passes counts", () => {
  const board = read("components/sprint/SprintBoard.tsx");
  assert.match(board, /<WarRoomChip priority=\{warRoomPriorityOf\(task\.payload\)\} \/>/);
  assert.match(board, /<WarRoomChip priority=\{item\.war_room_priority\} \/>/);
  assert.match(read("components/war-room/WarRoomSlot.tsx"), /<WarRoomBanner room=\{room\} counts=\{counts\} \/>/);
});
