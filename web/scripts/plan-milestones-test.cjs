/* eslint-disable @typescript-eslint/no-require-imports */
// project-direction B5: the Sprint board shows each item's milestone and the
// sprint's off-roadmap count, and nothing for plans made before a direction.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

function load(file) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require });
  return exports;
}

const { offRoadmapCount, roadmapLine, milestoneChip } = load("lib/plan-milestones.ts");

const plan = {
  direction_version: 2,
  features: [{ milestone: "Solid core" }, { milestone: null }],
  bugs: [{ milestone: null }],
  docs: [{ milestone: "Adoption" }],
};

test("a plan made against a direction counts its off-roadmap items", () => {
  assert.equal(offRoadmapCount(plan), 2);
  assert.equal(roadmapLine(plan), "Direction v2 · 2 items off-roadmap");
  assert.equal(
    roadmapLine({ direction_version: 1, features: [{ milestone: "A" }] }),
    "Direction v1 · every item on the roadmap",
  );
});

test("each item gets its milestone, or an off-roadmap chip", () => {
  assert.deepEqual({ ...milestoneChip(plan, { milestone: "Solid core" }) }, { label: "Solid core", offRoadmap: false });
  assert.deepEqual({ ...milestoneChip(plan, { milestone: null }) }, { label: "off-roadmap", offRoadmap: true });
});

test("a plan from before any direction shows neither chips nor a count", () => {
  const old = { features: [{ title: "x" }] };
  assert.equal(offRoadmapCount(old), null);
  assert.equal(roadmapLine(old), null);
  assert.equal(milestoneChip(old, {}), null);
  assert.equal(roadmapLine(null), null);
});

test("the board and the schema carry the milestone", () => {
  const board = read("components/sprint/SprintBoard.tsx");
  assert.match(board, /<MilestoneChip chip=\{milestoneChip\(card\.structured_plan, item\)\} \/>/);
  assert.match(board, /roadmapLine\(card\.structured_plan\)/);
  const schemas = read("lib/schemas.ts");
  assert.match(schemas, /milestone: z\s*\n?\s*\.string\(\)/);
  assert.match(schemas, /direction_version: z\.number\(\)/);
});
