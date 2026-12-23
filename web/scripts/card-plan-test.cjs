/* eslint-disable @typescript-eslint/no-require-imports */
// What a sprint card says it is waiting on, and the open-PR breakdown.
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
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, Date, Number, Math, Array, require });
  return mod;
}

const cp = load("lib/card-plan.ts");
const NOW = Date.parse("2026-12-16T12:00:00Z");
const fresh = "2026-12-16T10:00:00Z";
const card = (over = {}) => ({
  pr_state: "open", pr_url: "https://x/pull/1", column: "in_progress", ci_conclusion: null,
  ci_checked_at: fresh, review_status: "reviewing", iteration_count: 0, last_failure_kind: null,
  merge_blocked_reason: null, human_handoff_posted_at: null, live_crew: null, ...over,
});

test("a card without an open PR has no plan to show", () => {
  assert.equal(cp.cardPlan(card({ pr_state: "merged" }), NOW), null);
  assert.equal(cp.cardPlan(card({ pr_url: null }), NOW), null);
});

test("failing CI says the crew retries, and that nothing is needed yet", () => {
  const p = cp.cardPlan(card({ ci_conclusion: "failure", iteration_count: 1 }), NOW);
  assert.equal(p.who, "crew");
  assert.match(p.line, /retries a fix on its next sweep/);
  assert.match(p.line, /Fix attempts so far: 1/);
  assert.match(p.line, /Nothing is needed from you yet/);
  assert.equal(p.staleNote, null);
});

test("changes requested and conflicts each name who acts next", () => {
  assert.match(cp.cardPlan(card({ review_status: "changes_requested" }), NOW).line, /reviewer asked for changes/);
  assert.match(cp.cardPlan(card({ last_failure_kind: "merge_conflict" }), NOW).line, /resolves it on the next sweep/);
});

test("when the crew has given up, the card says it is the owner's move and what to do", () => {
  const byReason = cp.cardPlan(
    card({ ci_conclusion: "failure", merge_blocked_reason: "review_round cap of 2 exceeded; operator must intervene" }),
    NOW,
  );
  assert.equal(byReason.who, "owner");
  assert.match(byReason.line, /fix it, or close it/);
  const byHandoff = cp.cardPlan(card({ human_handoff_posted_at: "2026-12-10T00:00:00Z" }), NOW);
  assert.equal(byHandoff.who, "owner");
});

test("a live crew run beats a stale failure", () => {
  const p = cp.cardPlan(card({ ci_conclusion: "failure", live_crew: { crew: "engineer" } }), NOW);
  assert.match(p.line, /working on this right now/);
});

test("an old CI status is called out as old, a missing timestamp is admitted", () => {
  const old = cp.cardPlan(card({ ci_conclusion: "failure", ci_checked_at: "2026-12-07T10:47:00Z" }), NOW);
  assert.match(old.staleNote, /last checked 9 days ago/);
  assert.match(old.staleNote, /may be out of date/);
  const unknown = cp.cardPlan(card({ ci_conclusion: "failure", ci_checked_at: null }), NOW);
  assert.match(unknown.staleNote, /not recorded/);
  assert.equal(cp.cardPlan(card({ ci_checked_at: null }), NOW).staleNote, null); // nothing to be stale about
});

test("green CI in Review is the owner's merge; green elsewhere is the crew's review", () => {
  assert.equal(cp.cardPlan(card({ ci_conclusion: "success", column: "review" }), NOW).who, "owner");
  assert.equal(cp.cardPlan(card({ ci_conclusion: "success" }), NOW).who, "wait");
});

test("the breakdown accounts for every open PR and ignores closed ones", () => {
  const cards = [
    card({ column: "review", ci_conclusion: "success" }),
    card({ ci_conclusion: "failure" }),
    card({ review_status: "changes_requested" }),
    card({ ci_conclusion: "pending" }),
    card({ pr_state: "merged", column: "done" }),
  ];
  const b = cp.openPrBreakdown(cards);
  assert.equal(b.total, 4);
  assert.equal(b.readyToMerge, 1);
  assert.equal(b.beingFixed, 2);
  assert.equal(b.other, 1);
  assert.equal(b.readyToMerge + b.beingFixed + b.other, b.total);
  assert.match(cp.breakdownLine(b), /^4 open PRs: 1 ready to merge \(Review\), 2 being fixed/);
  assert.equal(cp.breakdownLine(cp.openPrBreakdown([])), "");
});

test("a no-CI PR is counted as 'no CI configured', not 'waiting on CI' (#318)", () => {
  const cards = [card({ ci_conclusion: "none" }), card({ ci_conclusion: "pending" })];
  const b = cp.openPrBreakdown(cards);
  assert.equal(b.total, 2);
  assert.equal(b.other, 2);
  assert.equal(b.noCi, 1);
  const line = cp.breakdownLine(b);
  assert.match(line, /1 in review or waiting on CI/);
  assert.match(line, /1 with no CI configured/);
});

// First-user test B3: the owner's own GitHub review, and a repair that never came.
test("an owner's GitHub change request is named as theirs, not a crew reviewer's", () => {
  const p = cp.cardPlan(
    card({ review_status: "not_started", gh_review_state: "changes_requested", repair_waiting_since: fresh }),
    NOW,
  );
  assert.equal(p.who, "crew");
  assert.match(p.line, /You asked for changes on GitHub/);
  assert.doesNotMatch(p.line, /A crew reviewer/);
});

test("a changes-requested PR with no fix for hours says the repair stalled", () => {
  const p = cp.cardPlan(
    card({ review_status: "changes_requested", gh_review_state: "changes_requested", repair_waiting_since: "2026-12-16T07:00:00Z" }),
    NOW,
  );
  assert.match(p.line, /no fix has been pushed in 5 hours/);
  assert.match(p.line, /stalled/);
  assert.doesNotMatch(p.line, /Nothing is needed from you/);
});

test("a fresh change request does not cry stall", () => {
  const p = cp.cardPlan(card({ review_status: "changes_requested", repair_waiting_since: fresh }), NOW);
  assert.doesNotMatch(p.line, /stalled/);
  assert.match(p.line, /An engineer is queued to push a fix/);
});

test("the breakdown counts an owner's change request as being fixed", () => {
  const b = cp.openPrBreakdown([
    card({ review_status: "not_started", gh_review_state: "changes_requested" }),
  ]);
  assert.equal(b.beingFixed, 1);
});
