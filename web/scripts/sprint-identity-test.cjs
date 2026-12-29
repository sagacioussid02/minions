process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #199: HQ must keep sprint proposals distinguishable.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "..", "lib/sprint-identity.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = {};
const tfSource = fs.readFileSync(path.join(__dirname, "..", "lib/time-format.ts"), "utf8");
const tfCompiled = ts.transpileModule(tfSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const tfMod = {};
vm.runInNewContext(tfCompiled, { exports: tfMod, require });
vm.runInNewContext(compiled, {
  exports: mod,
  require: (name) => (name === "./time-format" ? tfMod : require(name)),
});
const { latestSprintGoal, proposalIdentity } = mod;

const plan = (goal) => ({ goal, features: [], bugs: [], tech_debt: [], ops: [], docs: [] });

test("the header goal comes from the sprint the header names", () => {
  // Board order puts Sprint 1 first; the header names Sprint 3.
  const cards = [
    { sprint_number: 1, structured_plan: plan("Ship the README") },
    { sprint_number: 3, structured_plan: plan("Add CI") },
    { sprint_number: 2, structured_plan: plan("Fix login") },
  ];
  assert.equal(latestSprintGoal(cards, 3), "Add CI");
});

test("no goal is borrowed from another sprint", () => {
  const cards = [
    { sprint_number: 1, structured_plan: plan("Ship the README") },
    { sprint_number: 2, structured_plan: null },
  ];
  assert.equal(latestSprintGoal(cards, 2), undefined);
});

test("unnumbered boards fall back to the first goal", () => {
  assert.equal(latestSprintGoal([{ sprint_number: null, structured_plan: plan("g") }], undefined), "g");
});

test("a proposal names its sprint and when it was proposed", () => {
  assert.equal(
    proposalIdentity({ sprint_number: 2, proposed_at: "2026-12-04T21:50:32.483Z" }),
    "Sprint 2 · proposed Dec 4, 2:50 PM MST",
  );
  assert.equal(
    proposalIdentity({ sprint_number: null, proposed_at: "2026-12-04T21:50:32.483Z" }),
    "Unnumbered sprint · proposed Dec 4, 2:50 PM MST",
  );
});
