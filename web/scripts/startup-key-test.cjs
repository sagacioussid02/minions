/* eslint-disable @typescript-eslint/no-require-imports */
// beta-startup-lifecycle S-0: the startup key equals Python's for the same
// inputs. tests/fixtures/startup_keys.json is the shared contract; Python
// checks it in tests/test_startup_key_parity.py.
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
  const exports = {};
  vm.runInNewContext(compiled, { exports, require });
  return exports;
}

const { startupKey } = load("lib/startup-key.ts");
const fixture = JSON.parse(
  fs.readFileSync(path.join(__dirname, "..", "..", "tests", "fixtures", "startup_keys.json"), "utf8"),
);

test("TypeScript builds the shared keys", () => {
  for (const c of fixture.cases) {
    assert.equal(startupKey(c.tenant, c.project, c.generation), c.key);
  }
});

test("TypeScript refuses the shared bad inputs", () => {
  for (const c of fixture.invalid) {
    assert.throws(() => startupKey(c.tenant, c.project, c.generation));
  }
});
