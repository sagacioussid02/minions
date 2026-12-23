/* eslint-disable @typescript-eslint/no-require-imports */
// First-user test M2: a settings-history row names who made the change. The
// planning crew dropping a planned goal must not read as the owner's edit.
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
  vm.runInNewContext(compiled, { exports: mod });
  return mod;
}

const { historyActor } = load("lib/history-actor.ts");

test("the crew's own changes are named as the crew's", () => {
  assert.equal(historyActor("crew:planning"), "the crew (planning)");
  assert.equal(historyActor("crew:"), "the crew");
});

test("the migration and the owner keep their labels", () => {
  assert.equal(historyActor("migration"), "set up by Minions");
  assert.equal(historyActor("owner"), "you");
  assert.equal(historyActor(null), "you");
});

test("the settings section uses it", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "components/project/SettingsSection.tsx"), "utf8");
  assert.match(src, /historyActor\(h\.by\)/);
  assert.doesNotMatch(src, /h\.by === "migration" \? "set up by Minions" : "you"/);
});
