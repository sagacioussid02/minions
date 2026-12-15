/* eslint-disable @typescript-eslint/no-require-imports */
// Launch setup (openspec always-busy-crew, task 4): the owner's stage and brief.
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
    exports: mod, Date, console, Promise, Map, Set, JSON,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const ls = load("lib/launch-setup.ts");
const row = (over = {}) => ({
  project: "p", name: "p", stage: "fresh", stage_source: "classified", evidence: [],
  brief: { goal: "", poc_means: "" }, sprints_approved: 0, ...over,
});

test("only fresh and poc_ready are valid answers; unknown is not one", () => {
  assert.equal(ls.parseSetupInput({ project: "p", stage: "unknown" }), null);
  assert.equal(ls.parseSetupInput({ project: "p", stage: "nope" }), null);
  assert.deepEqual({ ...ls.parseSetupInput({ project: "p", stage: "fresh" }) }, { project: "p", stage: "fresh" });
});

test("an empty or project-less answer is rejected", () => {
  assert.equal(ls.parseSetupInput({ project: "p" }), null);
  assert.equal(ls.parseSetupInput({ stage: "fresh" }), null);
  assert.equal(ls.parseSetupInput(null), null);
  assert.equal(ls.parseSetupInput({ project: "p", goal: 5 }), null);
});

test("the owner can turn launch off or extend it, and nothing else is accepted", () => {
  assert.deepEqual({ ...ls.parseSetupInput({ project: "p", launch_mode: "off" }) }, { project: "p", launch_mode: "off" });
  assert.deepEqual({ ...ls.parseSetupInput({ project: "p", extend: true }) }, { project: "p", extend: true });
  assert.equal(ls.parseSetupInput({ project: "p", launch_mode: "maybe" }), null);
  assert.equal(ls.parseSetupInput({ project: "p", extend: false }), null);
  const src = fs.readFileSync(path.join(__dirname, "../lib/launch-setup.ts"), "utf8");
  assert.match(src, /patch\.launch_extended = true/);
});

test("the brief is trimmed and capped", () => {
  const out = ls.parseSetupInput({ project: "p", goal: "  hi  ", poc_means: "x".repeat(900) });
  assert.equal(out.goal, "hi");
  assert.equal(out.poc_means.length, ls.MAX_BRIEF);
});

test("what the card asks for follows what is recorded", () => {
  assert.equal(ls.setupNeeds(row({ stage: null })).pending, true);
  assert.equal(ls.setupNeeds(row({ stage: "unknown" })).chooseStage, true);
  assert.equal(ls.setupNeeds(row()).needsBrief, true);
  assert.equal(ls.setupNeeds(row({ brief: { goal: "a tracker", poc_means: "" } })).needsBrief, false);
  assert.equal(ls.setupNeeds(row({ stage: "poc_ready" })).needsBrief, false);
});

test("the card shows until sprint 1 is approved, or while something is unanswered", () => {
  assert.equal(ls.needsAttention(row({ stage: "poc_ready" })), true);
  assert.equal(ls.needsAttention(row({ stage: "poc_ready", sprints_approved: 1 })), false);
  assert.equal(ls.needsAttention(row({ stage: "unknown", sprints_approved: 2 })), true);
  assert.equal(ls.needsAttention(row({ sprints_approved: 2 })), true); // fresh, no brief
});

test("saving scopes the update to the tenant and to launch-eligible projects", () => {
  const src = fs.readFileSync(path.join(__dirname, "../lib/launch-setup.ts"), "utf8");
  assert.match(src, /UPDATE tenant_projects[\s\S]*WHERE tenant_id = \$\{tenantId\}/);
  assert.match(src, /launch_eligible' = 'true'/);
  assert.match(src, /stage_source = "owner"|patch\.stage_source = "owner"/);
});

test("Python and web agree on the signals", () => {
  const py = fs.readFileSync(path.join(__dirname, "../../src/minions/launch/stage.py"), "utf8");
  const block = py.slice(py.indexOf("SIGNALS = ("), py.indexOf(")", py.indexOf("SIGNALS = (") + 12));
  const pySignals = [...block.matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
  assert.deepEqual([...Object.keys(ls.SIGNAL_LABEL)], pySignals);
});

test("new projects are launch-eligible and carry the brief", () => {
  const src = fs.readFileSync(path.join(__dirname, "../lib/tenant-projects.ts"), "utf8");
  assert.match(src, /launch_eligible: true/);
  assert.match(src, /default_yes_enabled: false/);
  assert.match(src, /launch_brief: \{ goal, poc_means: pocMeans \}/);
});
