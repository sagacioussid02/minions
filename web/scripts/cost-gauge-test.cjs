/* eslint-disable @typescript-eslint/no-require-imports */
// Week-rollover regression: on Monday 00:00 UTC the spend gauge flipped to
// "No cost data recorded yet" even though the tenant had recorded spend the
// previous week. The gauge state must distinguish a zero week (lifetime > 0)
// from a tenant with genuinely no data.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, require });
  return mod;
}

const { costGaugeState } = load("lib/cost-gauge.ts");

test("spend this week -> has_data", () => {
  assert.equal(
    costGaugeState({ today_usd: 0, week_to_date_usd: 0.03, lifetime_usd: 0.03 }),
    "has_data",
  );
  assert.equal(
    costGaugeState({ today_usd: 0.01, week_to_date_usd: 0.01, lifetime_usd: 0.03 }),
    "has_data",
  );
});

test("zero week but lifetime spend exists -> zero_week, never no_data", () => {
  assert.equal(
    costGaugeState({ today_usd: 0, week_to_date_usd: 0, lifetime_usd: 0.03 }),
    "zero_week",
  );
});

test("no spend ever -> no_data", () => {
  assert.equal(
    costGaugeState({ today_usd: 0, week_to_date_usd: 0, lifetime_usd: 0 }),
    "no_data",
  );
});
