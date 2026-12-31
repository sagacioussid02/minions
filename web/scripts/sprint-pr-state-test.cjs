/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #228: a sprint card showed "PR is open" and "PR #2 MERGED" at the
// same time. The card's review label must derive from the synced pr_state
// (the same source as the MERGED label), not from the review_status stored
// in the engineer-run payload at review time.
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
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    console,
    require: () => stub,
  });
  return mod;
}

const { sprintReviewState } = load("lib/queries.ts");

function review(overrides = {}) {
  return sprintReviewState({
    column: "done",
    ci_conclusion: "success",
    explicit_review_status: null,
    explicit_reviewers: null,
    merge_blocked_reason: null,
    superseded_by_pr_url: null,
    superseded_at: null,
    human_handoff_posted_at: null,
    iteration_count: 0,
    qa_review_posted_at: null,
    operator_comment_posted: false,
    pr_state: null,
    can_auto_merge: false,
    ...overrides,
  });
}

test("a merged PR reads Merged even when the stored review status is stale (#228)", () => {
  // Sprint 1's shape: payload still says the PR needs the operator (written
  // at review time), while the synced pr_state says PR #2 merged.
  const r = review({ pr_state: "merged", explicit_review_status: "merge_blocked" });
  assert.equal(r.status, "merged");
  assert.equal(r.label, "Merged");
  assert.equal(r.lastAction, "The PR has shipped.");
});

test("a merged PR reads Merged when the stored review status says approved (#228)", () => {
  const r = review({ pr_state: "merged", explicit_review_status: "crew_approved" });
  assert.equal(r.status, "merged");
  assert.equal(r.label, "Merged");
});

test("a closed PR never reads as an open-PR state (#228)", () => {
  const r = review({ pr_state: "closed", explicit_review_status: "crew_approved" });
  assert.ok(r.status === "closed" || r.status === "superseded");
  assert.notEqual(r.label, "Crew approved");
});

test("an open PR still uses the stored review status", () => {
  const r = review({ column: "review", pr_state: "open", explicit_review_status: "crew_approved" });
  assert.equal(r.status, "crew_approved");
  assert.equal(r.label, "Crew approved");
});

test("a merged PR with no stored review status reads Merged", () => {
  const r = review({ pr_state: "merged" });
  assert.equal(r.status, "merged");
  assert.equal(r.label, "Merged");
});

// A merge or a close is not a review: reviewer chips show only what each
// reviewer actually did. A merged PR used to mark every reviewer approved
// (so QA read "passed" with no QA run) and a closed PR flipped "changes
// requested" to approved.
const reviewers = [
  { role: "creator", label: "Creator", status: "approved", detail: "self-review passed" },
  { role: "ttl", label: "TTL", status: "changes_requested", detail: "missing tests" },
  { role: "qa", label: "QA", status: "waiting", detail: "waiting for TTL" },
];
const byRole = (r) => Object.fromEntries(r.reviewers.map((x) => [x.role, x.status]));

test("a merged PR does not mark unrun reviewers approved", () => {
  const r = review({ pr_state: "merged", explicit_reviewers: reviewers });
  const s = byRole(r);
  assert.equal(s.qa, "not_run");
  assert.equal(s.ttl, "changes_requested");
  assert.equal(s.creator, "approved");
  assert.match(r.reviewers.find((x) => x.role === "qa").detail, /no review before the PR was merged/);
});

test("a closed PR keeps changes requested and never reads approved", () => {
  const r = review({ pr_state: "closed", explicit_reviewers: reviewers });
  const s = byRole(r);
  assert.equal(s.ttl, "changes_requested");
  assert.equal(s.qa, "not_run");
  assert.match(r.reviewers.find((x) => x.role === "qa").detail, /closed/);
});

// #318: a repo with no CI workflows can never produce the signal QA was
// "waiting on CI" for. The QA chip must say so plainly and not block.
test("a no-CI repo reads 'no CI configured' for QA, never 'waiting on CI' (#318)", () => {
  const r = review({ column: "review", pr_state: "open", ci_conclusion: "none" });
  const qa = r.reviewers.find((x) => x.role === "qa_engineer");
  assert.equal(qa.status, "not_run");
  assert.equal(qa.detail, "no CI configured");
  assert.notEqual(r.status, "ci_running");
});

test("a CI repo with pending checks still reads 'waiting on CI' (#318)", () => {
  const r = review({ column: "review", pr_state: "open", ci_conclusion: "pending" });
  assert.equal(r.status, "ci_running");
  const qa = r.reviewers.find((x) => x.role === "qa_engineer");
  assert.equal(qa.detail, "waiting on CI");
});

test("a checked PR with zero checks on a CI repo is its own state (#318)", () => {
  const r = review({
    column: "review",
    pr_state: "open",
    ci_conclusion: null,
    ci_checked_at: "2026-12-13T10:00:00.000Z",
  });
  const qa = r.reviewers.find((x) => x.role === "qa_engineer");
  assert.equal(qa.detail, "no checks reported yet");
});
