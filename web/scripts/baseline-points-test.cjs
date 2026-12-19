/* eslint-disable @typescript-eslint/no-require-imports */
// project-direction A1: "When minions started" is a few points of fact.
// Unknown facts are left out, never guessed.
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

const { baselinePoints, baselineNote } = load("lib/baseline.ts");

test("a typical library: stack, what it had and lacked, stage", () => {
  const points = baselinePoints({
    languages: { ts: 10, tsx: 2, js: 1 },
    has_tests: true,
    has_readme: true,
    has_ci: false,
    stage: "poc_ready",
  });
  assert.deepEqual([...points], [
    "TypeScript and JavaScript, 13 source files",
    "Had tests and a README; no CI",
    "Classified as a working proof of concept",
  ]);
});

test("unknown facts are left out", () => {
  const points = baselinePoints({ languages: { go: 3 }, has_tests: null, has_readme: null, has_ci: true });
  assert.deepEqual([...points], ["Go, 3 source files", "Had CI"]);
});

test("an empty repo says so", () => {
  assert.deepEqual([...baselinePoints({ languages: {}, package_files: [], has_ci: false })], [
    "No source code yet",
    "No CI",
  ]);
});

test("never more than three points", () => {
  const points = baselinePoints({
    languages: { py: 4 }, has_tests: false, has_readme: true, has_ci: true, stage: "fresh", open_issues: 9,
  });
  assert.equal(points.length, 3);
});

test("a reconstructed baseline says where it came from", () => {
  assert.match(baselineNote({ source: "reconstructed", captured_at: "", facts: {} }), /Reconstructed/);
  assert.equal(baselineNote({ source: "onboarding", captured_at: "", facts: {} }), null);
});
