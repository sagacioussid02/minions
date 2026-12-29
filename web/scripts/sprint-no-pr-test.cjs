/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #410: "PR opened" must be backed by a PR; a run that opened none says so.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, stubAll = false) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    console,
    require: (name) => (stubAll ? stub : require(name)),
  });
  return mod;
}

const { sprintReviewState } = load("lib/queries.ts", true);

function state(over) {
  return sprintReviewState({
    column: "in_progress", ci_conclusion: null, explicit_review_status: null, explicit_reviewers: null,
    merge_blocked_reason: null, superseded_by_pr_url: null, superseded_at: null,
    human_handoff_posted_at: null, iteration_count: 0, qa_review_posted_at: null,
    operator_comment_posted: false, pr_state: null, can_auto_merge: false, ...over,
  });
}
const creator = (s) => s.reviewers.find((r) => r.role === "engineer");

test("a run with no PR does not say 'PR opened'", () => {
  const s = state({ pr_url: null, pr_number: null, skip_reason: "claim check failed twice; no PR opened: CI file missing" });
  assert.equal(creator(s).detail, "no PR was opened");
  assert.equal(creator(s).status, "blocked");
  assert.equal(s.label, "No PR opened");
  assert.match(s.lastAction, /CI file missing/);
  assert.match(s.lastAction, /re-plan/);
});

test("with no recorded reason it still says no PR and where to look", () => {
  const s = state({ pr_url: null, pr_number: null, skip_reason: null });
  assert.equal(s.label, "No PR opened");
  assert.match(s.lastAction, /Crew Jobs/);
});

test("a run with a PR still reads PR opened", () => {
  const s = state({ pr_url: "https://example.test/pull/1", pr_number: 1, column: "review" });
  assert.equal(creator(s).detail, "PR opened");
  assert.notEqual(s.label, "No PR opened");
});

test("a PR whose CI result is known is never reported as missing", () => {
  const s = state({ pr_url: null, pr_number: null, ci_conclusion: "failure" });
  assert.notEqual(s.label, "No PR opened");
});

test("callers that do not say whether a PR exists keep the old behaviour", () => {
  assert.equal(creator(state({})).detail, "PR opened");
});
