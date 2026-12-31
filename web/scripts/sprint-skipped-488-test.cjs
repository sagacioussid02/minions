/* eslint-disable @typescript-eslint/no-require-imports */
// #488: a skipped sprint's feed row names what was dropped and why.
// The grounding check computes a verdict per proposed item — item title
// plus its named contradiction ("plans work on #1, which is already
// closed") — and the record carries them. The renderer must list them,
// not bundle a guess at the causes ("closed issues, another stack's
// tools, or CI that doesn't exist"), and the other skip reasons (repo
// unreadable, needs a launch brief) must not wear the rejection's text.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}, extra = "") {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8") + extra;
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    Date,
    console,
    process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const roles = load("lib/roles.ts");
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"),
  "./roles": roles,
  "./error-presentation": ep,
});

const skipped = (payload, over = {}) => ({
  ts: "2026-12-17T23:21:03Z",
  event: "sprint_skipped",
  project: "beta",
  role: null,
  crew: "weekly_planning",
  error: null,
  payload,
  ...over,
});

test("the row lists each dropped item with its named contradiction", () => {
  const line = renderer.describe(
    skipped({
      sprint_number: 3,
      dropped: [
        '"Close issue #1" (plans work on #1, which is already closed)',
        '"Add jest tests" (uses jest (node), but this repo is python)',
      ],
      dropped_total: 2,
    }),
  );
  assert.equal(
    line,
    'No sprint 3 for beta: 2 proposed items contradicted the repo — "Close issue #1" (plans work on #1, which is already closed); "Add jest tests" (uses jest (node), but this repo is python)',
  );
  assert.ok(!line.includes("another stack's tools"));
});

test("items the payload could not carry are counted, not silently dropped", () => {
  const line = renderer.describe(
    skipped({
      dropped: ['"A" (assumes CI exists, but the repo has no CI workflow)'],
      dropped_total: 4,
    }),
  );
  assert.equal(
    line,
    'No sprint for beta: 4 proposed items contradicted the repo — "A" (assumes CI exists, but the repo has no CI workflow); and 3 more',
  );
});

test("one dropped item reads in the singular", () => {
  const line = renderer.describe(
    skipped({
      dropped: ['"A" (plans work on #2, which is already closed)'],
      dropped_total: 1,
    }),
  );
  assert.match(line, /^No sprint for beta: 1 proposed item contradicted the repo — /);
});

test("a repo that could not be read is not reported as a rejection", () => {
  const line = renderer.describe(
    skipped({ reason: "repo_unreadable", detail: "GitHubError: not found" }),
  );
  assert.equal(
    line,
    "No sprint for beta: the repo could not be read, so nothing was planned: GitHubError: not found",
  );
});

test("a fresh project waiting on its launch brief says so", () => {
  const line = renderer.describe(skipped({ reason: "needs_launch_brief" }));
  assert.equal(
    line,
    "No sprint for beta: a fresh project needs a launch brief before the crew can plan",
  );
});

test("a legacy row without the items falls back without inventing causes", () => {
  const line = renderer.describe(skipped({ sprint_number: 1 }));
  assert.equal(
    line,
    "No sprint 1 for beta: nothing proposed survived the check against the repo",
  );
});

test("the bundled-causes sentence is gone from the renderers", () => {
  for (const file of ["lib/activity-renderer.ts", "lib/stage-sentences.ts"]) {
    const src = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
    assert.ok(!src.includes("another stack's tools"), file);
    assert.ok(!src.includes("every proposed item contradicted the repo"), file);
  }
});
