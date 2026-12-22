/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #389: a withdrawn proposal reads as withdrawn, an undecided one shows
// how long it has waited.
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
    exports: mod, Date, Number, Math, console, process: { env: {} },
    require: (name) => (stubAll || name.startsWith("./") ? stub : require(name)),
  });
  return mod;
}

const { sprintReviewState } = load("lib/queries.ts", true);
const { waitingLabel } = load("lib/decisions-inbox.ts");

function closed(reason, status = "timed_out") {
  return sprintReviewState({
    decision_status: status, resolved_reason: reason, column: "done", ci_conclusion: null,
    explicit_review_status: null, explicit_reviewers: null, merge_blocked_reason: null,
    superseded_by_pr_url: null, superseded_at: null, human_handoff_posted_at: null,
    iteration_count: 0, qa_review_posted_at: null, operator_comment_posted: false,
    pr_state: null, can_auto_merge: false,
  });
}

test("a proposal the system withdrew reads as withdrawn, with its reason", () => {
  const s = closed("withdrawn by the system: it no longer holds against the repo: x.");
  assert.equal(s.label, "Withdrawn");
  assert.match(s.lastAction, /no longer holds against the repo/);
  assert.doesNotMatch(s.lastAction, /Expired/);
});

test("a plain timeout still reads as expired, and a rejection as rejected", () => {
  assert.equal(closed("timeout (no operator response in 72h)").label, "Expired");
  assert.equal(closed("operator rejected", "rejected").label, "Rejected");
});

test("waiting shows nothing under an hour, hours under two days, then days", () => {
  const now = Date.parse("2026-12-17T12:00:00Z");
  const at = (h) => new Date(now - h * 3600_000).toISOString();
  assert.equal(waitingLabel(at(0.5), now), null);
  assert.equal(waitingLabel(at(5), now), "waiting 5h");
  assert.equal(waitingLabel(at(47), now), "waiting 47h");
  assert.equal(waitingLabel(at(49), now), "waiting 2d");
  assert.equal(waitingLabel("not a date", now), null);
});
