/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #392, ask 2: finishing setup for a project the tenant already has must
// not count that project against the plan cap again.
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
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    console,
    Set,
    require: (name) => (name.startsWith("./") || name.startsWith("@/") ? stub : require(name)),
  });
  return mod;
}

const { exceedsProjectCap } = load("lib/tenant-projects.ts");

test("re-saving the one project a cap-1 tenant has does not exceed the cap", () => {
  assert.equal(exceedsProjectCap(["demo"], ["demo"], 1), false);
});

test("adding a second project to a cap-1 tenant does exceed it", () => {
  assert.equal(exceedsProjectCap(["demo"], ["demo", "other"], 1), true);
  assert.equal(exceedsProjectCap(["demo"], ["other"], 1), true);
});

test("a fresh tenant is held to the cap by the number of new projects", () => {
  assert.equal(exceedsProjectCap([], ["a", "b"], 2), false);
  assert.equal(exceedsProjectCap([], ["a", "b", "c"], 2), true);
});

test("the same project submitted twice counts once", () => {
  assert.equal(exceedsProjectCap([], ["a", "a"], 1), false);
});

test("the route uses the rule and no longer counts submitted projects as all new", () => {
  const route = fs.readFileSync(path.join(__dirname, "..", "app/api/onboard/projects/route.ts"), "utf8");
  assert.match(route, /exceedsProjectCap\(/);
  assert.doesNotMatch(route, /existing \+ projects\.length/);
});
