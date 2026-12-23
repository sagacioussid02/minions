/* eslint-disable @typescript-eslint/no-require-imports */
// #299 D3: a sprint skipped because nothing was grounded says why in the feed.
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
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, Date, Number, String, JSON, Array, console, process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const roles = load("lib/roles.ts");
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": ep });
const vocab = load("lib/vocabulary.ts");

test("a skipped sprint names the sprint, the project and why", () => {
  const line = renderer.describe({
    event: "sprint_skipped", project: "demo-site", role: null, crew: "weekly_planning",
    payload: { sprint_number: 21, dropped: ['"Close issue #1" (…)', '"Confirm CI is live" (…)'] },
  });
  assert.equal(
    line,
    'No sprint 21 for demo-site: 2 proposed items contradicted the repo — "Close issue #1" (…); "Confirm CI is live" (…)',
  );
  assert.equal(vocab.eventPhrase("sprint_skipped"), "skipped a sprint: nothing grounded");
});

test("a closed launch sprint shows the crew's own summary line", () => {
  const line = renderer.describe({
    event: "launch_sprint_closed", project: "demo-site", role: null, crew: "launch",
    payload: { summary: "Sprint 1 closed: 4 merged, 1 slipped. Launch sprint 2 of 3 is planned within 24h of this sprint's approval." },
  });
  assert.match(line, /^Sprint 1 closed: 4 merged, 1 slipped\./);
  assert.equal(vocab.eventPhrase("launch_sprint_closed"), "closed a launch sprint");
  assert.doesNotMatch(
    renderer.describe({ event: "launch_sprint_closed", project: "p", role: null, crew: "launch", payload: {} }),
    /_/,
  );
});
