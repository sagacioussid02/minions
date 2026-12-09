/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #227: after approving, the card must not look pre-approval.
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

const { approvedCard, withApproved } = load("lib/sprint-approval.ts");
const { sprintReviewState } = load("lib/queries.ts", true);
const NOW = new Date("2026-12-07T22:44:14Z");
const plain = (v) => JSON.parse(JSON.stringify(v));

function card(overrides = {}) {
  return {
    decision_id: "d6", column: "awaiting_you", review_status: "not_started",
    review_status_label: "Awaiting your approval", crew_last_action: "Waiting for you",
    execution_job: null, ...overrides,
  };
}

test("approving moves the card to Approved with a queued engineer run, at once", () => {
  const c = approvedCard(card(), NOW);
  assert.equal(c.column, "approved");
  assert.equal(c.review_status_label, "Approved · queued");
  assert.equal(approvedCard(card({ notification_error: "boom" }), NOW).notification_error, null);
  assert.deepEqual(plain(c.execution_job), {
    status: "pending", run_at: "2026-12-07T22:44:14.000Z", attempts: 0, last_error: null,
  });
});

test("only the approved card changes", () => {
  const board = { projects: ["p"], cards: [card(), card({ decision_id: "d7" })], viewer_is_founder: false };
  const next = withApproved(board, "d6", NOW);
  assert.equal(next.cards[0].column, "approved");
  assert.equal(next.cards[1].column, "awaiting_you");
  assert.equal(withApproved(undefined, "d6", NOW), undefined);
});

function review(column) {
  return sprintReviewState({
    column, ci_conclusion: null, explicit_review_status: null, explicit_reviewers: null,
    merge_blocked_reason: null, superseded_by_pr_url: null, superseded_at: null,
    human_handoff_posted_at: null, iteration_count: 0, qa_review_posted_at: null,
    operator_comment_posted: false, pr_state: null, can_auto_merge: false,
  });
}

test("before and after approval read differently (no 'Not in review' for both)", () => {
  assert.equal(review("awaiting_you").label, "Awaiting your approval");
  assert.equal(review("approved").label, "Approved · queued");
  assert.notEqual(review("awaiting_you").label, review("approved").label);
});
