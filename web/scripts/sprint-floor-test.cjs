/* eslint-disable @typescript-eslint/no-require-imports */
// delivery-floor task 2: the project page shows the latest `sprint_floor`
// activity record the Python sweep wrote — display only, no recomputation.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
const read = (f) => fs.readFileSync(path.join(WEB, f), "utf8");

function load(file) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, Date, JSON, Number, Array, String, Set });
  return mod;
}

const floor = load("lib/sprint-floor.ts");
const ROW = {
  payload: JSON.stringify({
    timestamp: "2026-12-24T12:00:00Z",
    event: "sprint_floor",
    run_id: "sprint-floor-d-9-below_floor",
    crew: "sprint_audit",
    project: "demo",
    decision_id: "d-9",
    agents: [],
    sprint_number: 3,
    crew_ready: 1,
    merged: 0,
    waiting_on_owner: 1,
    target: 2,
    basis: "crew_ready",
    verdict: "below_floor",
    closed: true,
  }),
  ts: new Date("2026-12-24T12:00:00Z"),
};

test("a stored floor record becomes the line the UI shows", () => {
  const v = floor.toFloorView(ROW);
  assert.equal(v.verdict, "below_floor");
  assert.equal(v.crew_ready, 1);
  assert.equal(v.waiting_on_owner, 1);
  assert.equal(v.target, 2);
  assert.equal(v.basis, "crew_ready");
  assert.equal(
    floor.floorLine(v),
    "Sprint 3: 1 ready · 0 merged · 1 waiting on you (floor: 2 crew-ready)",
  );
  assert.equal(floor.FLOOR_VERDICT_LABEL[v.verdict], "BELOW FLOOR");
});

test("the merged basis and a waiver reason read from the record", () => {
  const v = floor.toFloorView({
    payload: {
      decision_id: "d-9",
      sprint_number: 4,
      crew_ready: 2,
      merged: 1,
      waiting_on_owner: 1,
      target: 2,
      basis: "merged",
      verdict: "waived",
      closed: true,
      waiver_reason: "Waive it — holidays.",
    },
    ts: new Date("2026-12-25T12:00:00Z"),
  });
  assert.equal(v.basis, "merged");
  assert.equal(v.waiver_reason, "Waive it — holidays.");
  assert.match(floor.floorLine(v), /\(floor: 2 merged\)/);
});

test("malformed records are dropped, never guessed", () => {
  assert.equal(floor.toFloorView({ payload: "{not json", ts: new Date() }), null);
  assert.equal(
    floor.toFloorView({ payload: JSON.stringify({ verdict: "great" }), ts: new Date() }),
    null,
  );
});

test("the latest-record read is tenant scoped and reads the record only", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [ROW];
  };
  const v = await floor.latestSprintFloor(db, "tenant-a", "demo");
  assert.equal(v.decision_id, "d-9");
  assert.match(calls[0].text, /FROM activity_log\s+WHERE tenant_id = \?/);
  assert.equal(calls[0].values[0], "tenant-a");
  assert.match(calls[0].text, /event = 'sprint_floor'/);
  // No recomputation in the web layer: the read touches no other table.
  assert.doesNotMatch(calls[0].text, /sprint_audits|engineer_runs|tasks/);
});

test("same-ts records tiebreak on sprint_number: the higher sprint wins", async () => {
  const ts = new Date("2026-12-24T12:00:00Z");
  const rowFor = (n) => ({
    payload: JSON.stringify({ ...JSON.parse(ROW.payload), decision_id: `d-${n}`, sprint_number: n }),
    ts,
  });
  const rows = [rowFor(3), rowFor(4)];
  const calls = [];
  // Mock db following the file's tagged-template pattern, emulating the
  // ORDER BY the query asks Postgres for (ts DESC, then the sprint_number
  // tiebreak when present) so a dropped tiebreak fails this test.
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    calls.push({ text, values });
    const sorted = [...rows].sort((a, b) => {
      const byTs = b.ts - a.ts;
      if (byTs !== 0) return byTs;
      if (!/\(payload->>'sprint_number'\)::int DESC NULLS LAST/.test(text)) return 0;
      const an = JSON.parse(a.payload).sprint_number;
      const bn = JSON.parse(b.payload).sprint_number;
      if (an == null && bn == null) return 0;
      if (an == null) return 1;
      if (bn == null) return -1;
      return bn - an;
    });
    return sorted.slice(0, 1);
  };
  const v = await floor.latestSprintFloor(db, "tenant-a", "demo");
  assert.match(
    calls[0].text,
    /ORDER BY ts DESC, \(payload->>'sprint_number'\)::int DESC NULLS LAST\s+LIMIT 1/,
  );
  assert.equal(v.sprint_number, 4);
  assert.equal(v.decision_id, "d-4");
});

test("the project page renders the floor line from the record", () => {
  const page = read("app/hq/projects/[slug]/page.tsx");
  assert.match(page, /latestSprintFloor\(db, tenant\.tenant_id, project\.name\)/);
  assert.match(page, /<FloorLine floor=\{floor\}/);
  const line = read("components/sprint/FloorLine.tsx");
  assert.match(line, /floorLine\(floor\)/);
  assert.match(line, /FLOOR_VERDICT_LABEL\[floor\.verdict\]/);
});
