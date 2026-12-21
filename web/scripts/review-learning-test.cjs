/* eslint-disable @typescript-eslint/no-require-imports */
// engineer-learning task 3: the console computes the same guidance and the
// same before/after counts as src/minions/learning/reviews.py. The sample is
// the one tests/test_engineer_learning_measured.py pins.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
const RULES = require("../lib/generated/review-themes.json");
const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, "lib/review-learning.ts"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
}).outputText;
const mod = {};
vm.runInNewContext(compiled, {
  exports: mod, JSON, Math, Map, Set, Object, Array,
  require: (name) => (name === "./generated/review-themes.json" ? { default: RULES, ...RULES } : require(name)),
});
const same = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b));

const SEAT = "engineer@demo#1";
const row = (pr, themes, seat = SEAT, role = "qa_engineer") => ({
  agent_id: seat,
  source_id: `https://github.com/acme/demo/pull/${pr}#${role}#0`,
  themes,
  created_at: `2026-12-01T${String(pr).padStart(2, "0")}:00:00Z`,
});
const SAMPLE = [
  [1, ["tests"]], [2, ["docs"]], [3, ["tests", "naming"]], [4, []],
  [5, ["naming"]], [6, ["tests"]], [7, []], [8, []],
].map(([pr, themes]) => row(pr, themes));

test("before and since each line appeared, as Python counts them", () => {
  same(
    mod.measured(SAMPLE).map((e) => [e.theme, e.before, e.beforePrs, e.since, e.sincePrs]),
    [["tests", 2, 3, 1, 5], ["naming", 2, 5, 0, 3]],
  );
});

test("guidance: themes on two of the last five reviewed PRs, most frequent first", () => {
  const rows = [
    row(1, ["docs", "naming"]), row(2, ["docs"]), row(3, ["tests"]),
    row(3, ["tests", "error_handling"], SEAT, "ttl"), row(4, ["error_handling"]),
    row(5, ["tests"]), row(6, []),
  ];
  same(mod.guidanceFor(rows).map((g) => [g.theme, g.prs, g.window]), [["tests", 2, 5], ["error_handling", 2, 5]]);
  assert.match(mod.guidanceFor(rows)[0].line, /^Add tests/);
});

test("one entry per seat; a theme the rules do not know is ignored", () => {
  const rows = [...SAMPLE, row(1, ["tests"], "engineer@demo"), row(2, ["made_up"], "engineer@demo"), row(3, ["made_up"], "engineer@demo")];
  const seats = mod.seatLearning(rows);
  // The sample's last five PRs repeat no theme: the lines have faded, the counts remain.
  same(
    seats.map((s) => [s.seat, s.reviewedPrs, s.guidance.length, s.effects.length]),
    [["engineer@demo", 3, 0, 0], ["engineer@demo#1", 8, 0, 2]],
  );
});
