/* eslint-disable @typescript-eslint/no-require-imports */
// leadership-kpis task 3: values, change, not-measured reasons and the stale flag.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const src = fs.readFileSync(path.join(__dirname, "..", "lib/kpis.ts"), "utf8");
const out = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const k = {};
vm.runInNewContext(out, { exports: k, Math, Number, Date, Object });

const NOW = Date.parse("2026-12-22T12:00:00Z");
const def = (key, good, target = null, active = true) => ({ key, label: key, unit: "%", good, target, active, set_by: "principal_engineer" });
const val = (key, day, value, reason = null) => ({ key, day, value, samples: 5, reason });

test("latest value, change over the window, and whether it got better", () => {
  const d = k.buildKpiPanel(
    [def("up", "up", 80), def("down", "down", 10)],
    [val("up", "2026-12-10", 70), val("up", "2026-12-21", 75), val("down", "2026-12-10", 10), val("down", "2026-12-21", 14)],
    "2026-12-22T06:00:00Z",
    NOW,
  );
  const [up, down] = d.kpis;
  assert.deepEqual([up.value, up.change, up.better, up.onTarget], [75, 5, true, false]);
  assert.deepEqual([down.value, down.change, down.better, down.onTarget], [14, 4, false, false]);
  assert.equal(d.stale, false);
});

test("a KPI that is not measured says why and shows no zero", () => {
  const d = k.buildKpiPanel([def("a", "up"), def("b", "up")], [val("a", "2026-12-21", null, "only 1 in the last 14 days (needs 3)")], "2026-12-22T06:00:00Z", NOW);
  assert.equal(d.kpis[0].value, null);
  assert.match(d.kpis[0].reason, /needs 3/);
  assert.equal(d.kpis[1].reason, "Not computed yet");
  assert.equal(d.kpis[0].change, null);
});

test("stale after 36 hours, and when never computed", () => {
  assert.equal(k.isStale("2026-12-21T01:00:00Z", NOW), false); // 35 h
  assert.equal(k.isStale("2026-12-20T23:00:00Z", NOW), true); // 37 h
  assert.equal(k.isStale(null, NOW), true);
});

test("the page and the API are wired", () => {
  const page = fs.readFileSync(path.join(__dirname, "..", "app/hq/projects/[slug]/page.tsx"), "utf8");
  assert.match(page, /<KpiPanel project=\{project\.name\} data=\{kpis\}/);
  const api = fs.readFileSync(path.join(__dirname, "..", "app/api/kpis/route.ts"), "utf8");
  assert.match(api, /WHERE tenant_id = \$\{tenant\.tenant_id\}::uuid AND project = \$\{project\} AND key = \$\{key\}/);
});

test("outcome KPIs: the latest report, the change since the one before, target met", () => {
  const defs = [{ ...def("outcome:abc", "up", 100), unit: "users" }, def("outcome:none", "up")];
  const o = k.buildOutcomes(defs, [val("outcome:abc", "2026-12-01", 60), val("outcome:abc", "2026-12-20", 120)]);
  assert.deepEqual([o[0].value, o[0].reportedOn, o[0].change, o[0].onTarget], [120, "2026-12-20", 60, true]);
  assert.deepEqual([o[1].value, o[1].reportedOn, o[1].onTarget], [null, null, null]);
  assert.equal(k.formatValue(120, "users"), "120 users");
  assert.equal(k.formatValue(7, ""), "7");
});

test("outcomes are loaded apart from technical KPIs, and the report route is wired", () => {
  const lib = fs.readFileSync(path.join(__dirname, "..", "lib/kpis.ts"), "utf8");
  assert.match(lib, /kind = 'technical'/);
  assert.match(lib, /kind = 'outcome'/);
  const route = fs.readFileSync(path.join(__dirname, "..", "app/api/kpis/report/route.ts"), "utf8");
  assert.match(route, /WHERE tenant_id = \$\{tenant\.tenant_id\}::uuid AND project = \$\{project\} AND key = \$\{key\}/);
  assert.match(route, /kind = 'outcome'/);
  const page = fs.readFileSync(path.join(__dirname, "..", "app/hq/projects/[slug]/page.tsx"), "utf8");
  assert.match(page, /<OutcomePanel project=\{project\.name\} outcomes=\{outcomes\}/);
});
