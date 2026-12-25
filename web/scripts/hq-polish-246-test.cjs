/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #246 (remaining items after #251): every roster card rendered an
// "unknown" model-tier chip (listActiveAgents has no model data, so tier is
// always "unknown"), and sprint card summaries/goals truncated with only a
// hover title as the way to read the rest.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const root = path.join(__dirname, "..");
const modulesDir = process.env.MINIONS_WEB_NODE_MODULES ?? path.join(root, "node_modules");
const ts = require(path.join(modulesDir, "typescript"));

function load(file) {
  const source = fs.readFileSync(path.join(root, file), "utf8");
  const compiled = ts.transpileModule(source, {
    fileName: "test.ts",
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports });
  return exports;
}

function read(file) {
  return fs.readFileSync(path.join(root, file), "utf8");
}

test("previewText only truncates text longer than the preview budget", () => {
  const { previewText } = load("lib/expandable.ts");
  // Spread into this realm: the module runs in its own vm context.
  assert.deepEqual({ ...previewText("short goal", 90) }, { truncated: false, preview: "short goal" });
  const long = "x".repeat(200);
  const r = previewText(long, 90);
  assert.equal(r.truncated, true);
  assert.equal(r.preview.length, 90);
  assert.ok(r.preview.endsWith("…"));
});

test("sprint card summary and goal expand instead of truncating (#246)", () => {
  const board = read("components/sprint/SprintBoard.tsx");
  assert.ok(board.includes('import { ExpandableText } from "@/components/ExpandableText"'));
  // The old hard truncation of the story summary is gone.
  assert.ok(!board.includes("{truncate(card.summary, 90)}"));
  assert.ok(!board.includes("line-clamp-2 rounded-md border-l-2"));
  const expandable = read("components/ExpandableText.tsx");
  assert.ok(expandable.includes("<details"));
  assert.ok(expandable.includes("show more"));
});

test("roster cards never render an 'unknown' model-tier chip (#246)", () => {
  const grid = read("components/roster/RosterGrid.tsx");
  assert.ok(grid.includes('a.tier !== "unknown"'));
  const detail = read("components/roster/RosterDetail.tsx");
  assert.ok(detail.includes('agent.tier !== "unknown"'));
});
