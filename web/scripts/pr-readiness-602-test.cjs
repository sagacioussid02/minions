process.env.TZ = "UTC";
/* eslint-disable @typescript-eslint/no-require-imports */
// Review of #602, finding 2: one PR read as "ready to merge" in the board's
// summary and "repair stalled" on its card. These tests drive the real board
// query's column rule (in PGlite), listSprintBoard, the merge pre-check, the
// card line and the open-PR breakdown with the same PR, and require them to
// agree. They tighten only: no backend approval gate is relaxed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const TID = "00000000-0000-0000-0000-000000000001";
const NOW = Date.parse("2026-12-23T12:00:00Z");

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

const cp = load("lib/card-plan.ts");

// The exact combination from the review.
const REVIEWED = {
  ci_conclusion: "success",
  explicit_review_status: "crew_approved",
  gh_review_state: "changes_requested",
  gh_changes_requested_at: "2026-12-23T11:00:00Z",
};

function boardRow(over = {}) {
  return {
    decision_id: "d-5", project: "demo-site", type: "sprint", decision_status: "executed",
    risk: "low", created_at: new Date("2026-12-22T09:00:00Z"),
    resolved_at: new Date("2026-12-22T10:00:00Z"), resolved_reason: null,
    summary: "Sprint 2", rationale: null, diff_or_plan: null, sprint_number: 2,
    structured_plan: null, priority: "p3", expedited: false, requested_by_role: null,
    dispatch_status: null, notification_error: null, dispatch_at: null,
    proposer_role: "product_owner", proposer_display_name: null,
    has_security_review: false, has_devils_advocate: false,
    column: "review", // what an older column rule gave this PR
    pr_url: "https://github.com/acme/demo/pull/5", pr_state: "open", pr_number: 5,
    ci_conclusion: null, ci_checked_at: "2026-12-23T11:30:00Z", sync_error: null,
    explicit_review_status: null, explicit_reviewers: null, iteration_count: 0,
    last_failure_kind: null, last_followup_at: null, qa_review_posted_at: null,
    operator_comment_posted: true, merge_blocked_reason: null, superseded_by_pr_url: null,
    skip_reason: null, superseded_at: null, human_handoff_posted_at: null,
    gh_review_state: null, gh_changes_requested_at: null, gh_changes_requested_commit: null,
    gh_head_sha: null, gh_review_event_at: null, last_synced_at: null,
    crew_changes_requested_at: null, repair_status: null, repair_at: null,
    exec_job_status: null, exec_job_run_at: null, exec_job_attempts: null, exec_job_error: null,
    live_crew_name: null, live_crew_started_at: null, live_crew_agents: null,
    live_crew_run_id: null, stage_since: new Date("2026-12-22T10:00:00Z"),
    ...over,
  };
}

async function boardFor(over) {
  const queries = [];
  const db = async (strings) => {
    const text = strings.join("?");
    queries.push(text);
    if (/AS decision_status/.test(text)) return [boardRow(over)];
    if (/SELECT DISTINCT project/.test(text)) return [{ project: "demo-site" }];
    return [];
  };
  const q = load("lib/queries.ts", {
    "./db": { sql: () => db },
    "./tenant": { getTenantId: async () => TID, getCurrentTenant: async () => ({ tenant_id: TID }) },
    "./card-plan": cp,
  });
  const board = await q.listSprintBoard(undefined, "all");
  return { board, boardSql: queries.find((t) => /AS decision_status/.test(t)) };
}

test("the board, the pill, the merge button, the card line and the summary agree on the reviewed combination", async () => {
  const { board } = await boardFor(REVIEWED);
  assert.equal(board.cards.length, 1);
  const card = board.cards[0];
  assert.equal(card.column, "in_progress", "not in Review while changes are requested");
  assert.equal(card.can_auto_merge, false, "the merge button stays off");
  assert.equal(card.review_status, "changes_requested");
  assert.equal(card.review_status_label, "Changes requested on GitHub");
  const plan = cp.cardPlan(card, NOW);
  assert.match(plan.line, /^A reviewer on GitHub asked for changes 1 hour ago\. No fix is queued yet\.$/);
  const b = cp.openPrBreakdown([card]);
  assert.deepEqual([b.readyToMerge, b.beingFixed], [0, 1]);
});

test("the same PR with the GitHub request gone is ready on every surface", async () => {
  const { board } = await boardFor({ ...REVIEWED, gh_review_state: "approved", gh_changes_requested_at: null });
  const card = board.cards[0];
  assert.equal(card.column, "review");
  assert.equal(card.can_auto_merge, true);
  assert.equal(cp.cardPlan(card, NOW).line, "CI is green. Waiting for a merge.");
  assert.equal(cp.openPrBreakdown([card]).readyToMerge, 1);
});

test("a queue receipt from the repair path is carried to the card", async () => {
  const { board } = await boardFor({ ...REVIEWED, repair_status: "approved", repair_at: new Date("2026-12-23T11:10:00Z") });
  const card = board.cards[0];
  assert.equal(card.repair.status, "queued");
  assert.equal(card.repair.at, "2026-12-23T11:10:00.000Z");
  assert.match(cp.cardPlan(card, NOW).line, /A fix for the crew was queued/);
});

test("the board query reads the repair queue tenant-scoped, by this decision", async () => {
  const { boardSql } = await boardFor(REVIEWED);
  const fx = boardSql.slice(boardSql.indexOf("FROM decisions fd"));
  assert.match(fx, /fd\.tenant_id = \?/);
  assert.match(fx, /fr\.tenant_id = \?/);
  assert.match(fx, /fd\.payload->>'proposer_role' = 'fix_decision'/);
  assert.match(fx, /fd\.payload->>'original_decision_id' = d\.id::text/);
});

// The board query's own column rule, run in a real Postgres engine.
test("the board query's column rule puts a standing change request in In Progress (PGlite)", async (t) => {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const { boardSql } = await boardFor(REVIEWED);
  const m = boardSql.match(/CASE\s+WHEN d\.status = 'pending' THEN 'awaiting_you'[\s\S]*?END AS column/);
  assert.ok(m, "column CASE found");
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE d (id int, status text);
    CREATE TABLE er (id int, decision_id text, pr_state text, payload jsonb);
  `);
  const cases = [
    [{ ci_conclusion: "success", review_status: "crew_approved", gh_review_state: "changes_requested" }, "in_progress"],
    [{ ci_conclusion: "success", review_status: "changes_requested" }, "in_progress"],
    [{ ci_conclusion: "success", review_status: "crew_approved", gh_review_state: "approved" }, "review"],
    [{ ci_conclusion: "failure" }, "in_progress"],
  ];
  for (const [i, [payload]] of cases.entries()) {
    await db.query("INSERT INTO d VALUES ($1, 'executed')", [i]);
    await db.query("INSERT INTO er VALUES ($1, 'x', 'open', $2)", [i, JSON.stringify(payload)]);
  }
  const res = await db.query(`SELECT d.id, ${m[0].replace(/END AS column/, "END AS col")} FROM d JOIN er ON er.id = d.id ORDER BY d.id`);
  assert.deepEqual(res.rows.map((r) => r.col), cases.map((c) => c[1]));
  await db.close();
});

test("the server-side merge pre-check refuses a PR with a standing change request", async () => {
  const run = async (row) => {
    const db = async () => [row];
    const m = load("lib/mutations.ts", {
      "./db": { sql: () => db },
      "./tenant": { getTenantId: async () => TID },
    });
    return m.loadMergeContext("11111111-1111-4111-8111-111111111111");
  };
  const base = {
    project: "demo-site", status: "executed", risk: "low", pr_url: "https://github.com/acme/demo/pull/5",
    pr_number: 5, ci_conclusion: "success", pr_state: "open", gh_review_state: null, review_status: "crew_approved",
  };
  assert.equal((await run(base)).ok, true);
  const gh = await run({ ...base, gh_review_state: "changes_requested" });
  assert.equal(gh.ok, false);
  assert.match(gh.reason, /reviewer on GitHub/);
  assert.equal((await run({ ...base, review_status: "changes_requested" })).ok, false);
});
