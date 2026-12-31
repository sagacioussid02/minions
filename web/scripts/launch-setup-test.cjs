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

test("the launch budget must be a sane positive number", () => {
  assert.deepEqual(
    { ...ls.parseSetupInput({ project: "p", launch_budget_usd: 20 }) },
    { project: "p", launch_budget_usd: 20 },
  );
  assert.equal(ls.parseSetupInput({ project: "p", launch_budget_usd: 12.345 }).launch_budget_usd, 12.35);
  for (const bad of [0, -5, "20", NaN, Infinity, 100000, null]) {
    assert.equal(ls.parseSetupInput({ project: "p", launch_budget_usd: bad }), null, String(bad));
  }
  assert.equal(ls.DEFAULT_LAUNCH_BUDGET_USD, 15);
});

test("a budget change is saved with who and the old and new values", async () => {
  const calls = [];
  const db = (strings, ...values) => {
    const text = strings.join("?");
    calls.push({ text, values });
    if (text.includes("SELECT manifest_json->>'launch_budget_usd'")) return Promise.resolve([{ v: null }]);
    if (text.includes("UPDATE tenant_projects")) return Promise.resolve([{ project: "p", name: "Demo" }]);
    return Promise.resolve([]);
  };
  const ok = await ls.saveLaunchSetup(db, "t1", { project: "p", launch_budget_usd: 20 }, "user_1");
  assert.equal(ok, true);
  const insert = calls.find((c) => c.text.includes("INSERT INTO activity_log"));
  assert.ok(insert, "the change is recorded");
  const payload = JSON.parse(insert.values.find((v) => typeof v === "string" && v.startsWith("{")));
  assert.deepEqual(
    { old: payload.old_usd, now: payload.new_usd, by: payload.by },
    { old: 15, now: 20, by: "user_1" },
  );
  assert.match(payload.summary, /\$15\.00 to \$20\.00/);
  // Nothing is recorded when the project is not the tenant's.
  const calls2 = [];
  const none = await ls.saveLaunchSetup(
    (s) => { calls2.push(s.join("?")); return Promise.resolve([]); },
    "t1", { project: "x", launch_budget_usd: 20 }, "user_1",
  );
  assert.equal(none, false);
  assert.ok(!calls2.some((t) => t.includes("INSERT INTO activity_log")));
});
