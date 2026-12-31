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

// First-user test B3, and the review of #602: one readiness rule, neutral
// wording, and a clock and queue claim backed by recorded facts.
test("review of #602: green CI in Review with a standing GitHub request is being fixed, not ready", () => {
  // The exact combination from the review: open PR, column review, CI
  // success, GitHub changes_requested, crew approved.
  const c = card({
    column: "review", ci_conclusion: "success", review_status: "crew_approved",
    gh_review_state: "changes_requested", gh_changes_requested_at: fresh,
  });
  assert.equal(cp.prReadiness(c), "changes_requested");
  const b = cp.openPrBreakdown([c]);
  assert.equal(b.readyToMerge, 0);
  assert.equal(b.beingFixed, 1);
  const p = cp.cardPlan(c, NOW);
  assert.equal(p.who, "crew");
  assert.match(p.line, /asked for changes/);
  assert.doesNotMatch(p.line, /Waiting for a merge/);
});

test("a crew request for changes also outranks green CI in Review", () => {
  const c = card({ column: "review", ci_conclusion: "success", review_status: "changes_requested" });
  assert.equal(cp.prReadiness(c), "changes_requested");
  assert.equal(cp.openPrBreakdown([c]).readyToMerge, 0);
});

test("green CI in Review with nothing standing is the only ready-to-merge case", () => {
  const ready = card({ column: "review", ci_conclusion: "success", review_status: "crew_approved", gh_review_state: "approved" });
  assert.equal(cp.prReadiness(ready), "ready_to_merge");
  assert.equal(cp.cardPlan(ready, NOW).line, "CI is green. Waiting for a merge.");
  assert.equal(cp.openPrBreakdown([ready]).readyToMerge, 1);
  // The card line and the breakdown agree for every combination.
  for (const ci of [null, "none", "pending", "success", "failure"]) {
    for (const gh of [null, "approved", "changes_requested", "commented"]) {
      for (const rs of ["reviewing", "crew_approved", "changes_requested"]) {
        for (const column of ["review", "in_progress"]) {
          const c = card({ column, ci_conclusion: ci, gh_review_state: gh, review_status: rs });
          const readyLine = cp.cardPlan(c, NOW).line === "CI is green. Waiting for a merge.";
          assert.equal(cp.openPrBreakdown([c]).readyToMerge === 1, readyLine, JSON.stringify({ ci, gh, rs, column }));
        }
      }
    }
  }
});

test("a GitHub change request is credited to a reviewer on GitHub, never to 'you'", () => {
  const p = cp.cardPlan(
    card({ review_status: "not_started", gh_review_state: "changes_requested", gh_changes_requested_at: fresh }),
    NOW,
  );
  assert.match(p.line, /A reviewer on GitHub asked for changes 2 hours ago/);
  assert.doesNotMatch(p.line, /\bYou\b|\byou\b/);
});

test("the stall clock starts at the standing request, not at the run's age", () => {
  // A one-minute-old request on a day-old PR is not stalled (review finding 3).
  const p = cp.cardPlan(
    card({ gh_review_state: "changes_requested", gh_changes_requested_at: "2026-12-16T11:59:00Z", last_followup_at: "2026-12-15T09:00:00Z" }),
    NOW,
  );
  assert.doesNotMatch(p.line, /stalled/);
  assert.match(p.line, /less than an hour ago/);
  assert.doesNotMatch(p.line, /in \d+ hours ago/);
});

test("a request standing for hours with no queue receipt says the repair stalled", () => {
  const p = cp.cardPlan(
    card({ review_status: "changes_requested", crew_changes_requested_at: "2026-12-16T07:00:00Z" }),
    NOW,
  );
  assert.match(p.line, /A crew reviewer asked for changes 5 hours ago, and no fix has been queued or pushed since/);
  assert.doesNotMatch(p.line, /Nothing is needed from you/);
});

test("'queued' needs the repair queue's own record", () => {
  const without = cp.cardPlan(card({ review_status: "changes_requested", crew_changes_requested_at: fresh }), NOW);
  assert.doesNotMatch(without.line, /was queued/);
  assert.match(without.line, /No fix is queued yet/);
  const queued = cp.cardPlan(
    card({ review_status: "changes_requested", crew_changes_requested_at: "2026-12-16T07:00:00Z", repair: { status: "queued", at: "2026-12-16T07:30:00Z" } }),
    NOW,
  );
  assert.match(queued.line, /A fix for the crew was queued 4 hours ago and has not run yet/);
  // A repair record older than the standing request is for an earlier round.
  const old = cp.cardPlan(
    card({ review_status: "changes_requested", crew_changes_requested_at: "2026-12-16T07:00:00Z", repair: { status: "ran", at: "2026-12-15T07:00:00Z" } }),
    NOW,
  );
  assert.match(old.line, /stalled/);
});

test("an unrecorded request time is said plainly, not guessed", () => {
  const p = cp.cardPlan(card({ review_status: "changes_requested" }), NOW);
  assert.match(p.line, /HQ has no record of when/);
});

test("a fix pushed after the GitHub request waits on the reviewer", () => {
  const p = cp.cardPlan(
    card({
      gh_review_state: "changes_requested", gh_changes_requested_at: "2026-12-16T07:00:00Z",
      gh_changes_requested_commit: "aaa111", gh_head_sha: "bbb222",
    }),
    NOW,
  );
  assert.match(p.line, /A fix has been pushed since, and the reviewer has not looked at it yet/);
  assert.doesNotMatch(p.line, /stalled/);
});

test("a review event newer than the last sync is flagged as not yet read", () => {
  const p = cp.cardPlan(
    card({ column: "review", ci_conclusion: "success", gh_review_event_at: "2026-12-16T11:50:00Z", last_synced_at: "2026-12-16T11:00:00Z" }),
    NOW,
  );
  assert.match(p.staleNote, /A new review arrived on GitHub and HQ has not read it yet/);
  const synced = cp.cardPlan(
    card({ column: "review", ci_conclusion: "success", gh_review_event_at: "2026-12-16T11:00:00Z", last_synced_at: "2026-12-16T11:50:00Z" }),
    NOW,
  );
  assert.equal(synced.staleNote, null);
});
