process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #260: a rejected sprint proposal used to vanish from HQ — the board
// query gave rejected/timed-out Decisions no column and the card was dropped.
// It now stays listed under "Show unshipped" with a Rejected state and the
// reason recorded at reject time.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const TID = "00000000-0000-0000-0000-000000000001";

function load(file, imports = {}) {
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
    require: (name) => (name in imports ? imports[name] : stub),
  });
  return mod;
}

const { decisionStatusLine } = load("lib/sprint-status.ts", { "./time-format": load("lib/time-format.ts") });

// The row the board query returns for a rejected proposal. Its SQL column is
// whatever the query's CASE gives a rejected Decision, read back from the text.
function boardRow(sqlText, overrides = {}) {
  const status = overrides.decision_status ?? "rejected";
  const caseMatch = sqlText.match(/WHEN d\.status IN \('rejected', 'timed_out'\) THEN ('done'|NULL)/);
  assert.ok(caseMatch, "board query maps rejected/timed_out Decisions");
  return {
    decision_id: "d-7", project: "demo-site", type: "sprint", decision_status: status,
    risk: "low", created_at: new Date("2026-12-09T17:00:00Z"),
    resolved_at: new Date("2026-12-09T18:00:00Z"),
    resolved_reason: "scope too large for one sprint",
    summary: "Sprint 7", rationale: null, diff_or_plan: null, sprint_number: 7,
    structured_plan: null, priority: "p3", expedited: false, requested_by_role: null,
    dispatch_status: null, notification_error: null, dispatch_at: null,
    proposer_role: "product_owner", proposer_display_name: null,
    has_security_review: false, has_devils_advocate: false,
    column: caseMatch[1] === "NULL" ? null : "done",
    pr_url: null, pr_state: null, pr_number: null, ci_conclusion: null, sync_error: null,
    explicit_review_status: null, explicit_reviewers: null, iteration_count: 0,
    last_failure_kind: null, last_followup_at: null, qa_review_posted_at: null,
    operator_comment_posted: false, merge_blocked_reason: null, superseded_by_pr_url: null,
    superseded_at: null, human_handoff_posted_at: null, exec_job_status: null,
    exec_job_run_at: null, exec_job_attempts: null, exec_job_error: null,
    live_crew_name: null, live_crew_started_at: null, live_crew_agents: null,
    live_crew_run_id: null, stage_since: new Date("2026-12-09T18:00:00Z"),
    ...overrides,
  };
}

async function boardFor(overrides = {}) {
  const queries = [];
  const db = async (strings) => {
    const text = strings.join("?");
    queries.push(text);
    if (/AS decision_status/.test(text)) return [boardRow(text, overrides)];
    if (/SELECT DISTINCT project/.test(text)) return [{ project: "demo-site" }];
    return [];
  };
  const q = load("lib/queries.ts", {
    "./db": { sql: () => db },
    "./tenant": { getTenantId: async () => TID, getCurrentTenant: async () => ({ tenant_id: TID }) },
  });
  const board = await q.listSprintBoard(undefined, "all");
  return { board, queries };
}

test("a rejected proposal stays on the board as a closed Rejected card with its reason", async () => {
  const { board, queries } = await boardFor();
  const boardSql = queries.find((t) => /AS decision_status/.test(t));
  assert.match(boardSql, /resolved_reason/, "the reason is read from the Decision payload");
  assert.equal(board.cards.length, 1, "the rejected card is not dropped");
  const card = board.cards[0];
  assert.equal(card.column, "done");
  assert.equal(card.review_status, "rejected");
  assert.equal(card.review_status_label, "Rejected");
  assert.equal(card.resolved_reason, "scope too large for one sprint");
  assert.equal(card.crew_last_action, "Rejected by the owner: scope too large for one sprint");
  assert.equal(card.reviewers.length, 0);
  assert.equal(card.stalled, false);
});

test("an expired proposal is listed as Expired, not dropped", async () => {
  const { board } = await boardFor({
    decision_status: "timed_out",
    resolved_reason: "timeout (no operator response in 72h)",
  });
  assert.equal(board.cards.length, 1);
  assert.equal(board.cards[0].review_status, "timed_out");
  assert.equal(board.cards[0].review_status_label, "Expired");
  assert.match(board.cards[0].crew_last_action, /no operator response in 72h/);
});

test("the card's state line carries the owner's reject reason", () => {
  const line = decisionStatusLine({
    decision_status: "rejected",
    resolved_at: "2026-12-09T18:00:00.000Z",
    resolved_reason: "scope too large for one sprint",
    pr_state: null,
    pr_number: null,
  });
  assert.match(line, /^Rejected by you on Dec 9 · “scope too large for one sprint”$/);
});

test("a rejection with no recorded reason still reads cleanly", () => {
  const line = decisionStatusLine({
    decision_status: "rejected", resolved_at: null, resolved_reason: null, pr_state: null, pr_number: null,
  });
  assert.equal(line, "Rejected by you");
});

test("the board hides rejected and expired cards until Show unshipped is on", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "components/sprint/SprintBoard.tsx"), "utf8");
  const closed = src.match(/const CLOSED_REVIEW_STATES = new Set\((\[[^\]]*\])\)/);
  assert.ok(closed, "closed-state set exists");
  const states = JSON.parse(closed[1]);
  for (const s of ["closed", "superseded", "rejected", "timed_out"]) assert.ok(states.includes(s), s);
});

test("the toggle doesn't call every hidden sprint rejected", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "components/sprint/SprintBoard.tsx"), "utf8");
  assert.doesNotMatch(src, /closed\/rejected/);
  assert.match(src, /<span>Show unshipped<\/span>/);
  assert.match(src, /title=\{SHOW_UNSHIPPED_HINT\}/);
  const hint = src.match(/SHOW_UNSHIPPED_HINT =\s*"([^"]+)"/);
  assert.ok(hint, "hint exists");
  for (const w of ["PR closed without merging", "superseded", "rejected", "expired"]) assert.match(hint[1], new RegExp(w));
});
