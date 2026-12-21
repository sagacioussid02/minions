process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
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

const q = load("lib/job-queries.ts", {
  "./cron-schedule": { describeTime: () => "in 7 days" },
  "./error-presentation": { presentError: (e) => String(e) },
});
const launch = load("lib/launch-state.ts");

const plain = (v) => JSON.parse(JSON.stringify(v));
const RUN_AT = "2026-12-26T09:00:00.000Z";
const row = (overrides = {}) => ({
  project: "fresh-app",
  status: "pending",
  run_at: RUN_AT,
  pending_sprint: null,
  in_flight_sprint: null,
  ...overrides,
});

// ---- the ritual state: one gate, shared by Home and Crew (#533) -------------

test("a gated first planning reads as the analysis prerequisite, not the weekly slot", () => {
  const s = q.ritualStateFromRow(
    row({ analysis_pending: true, never_proposed: true }),
    "weekly_planning",
  );
  assert.deepEqual(plain(s), { project: "fresh-app", state: "analysis" });
  assert.equal(q.describeRitualState(s), "waiting for the initial repo analysis to finish");
});

test("the analysis prerequisite applies with no job queued, too", () => {
  const s = q.ritualStateFromRow(
    row({ status: null, run_at: null, analysis_pending: true, never_proposed: true }),
    "weekly_planning",
  );
  assert.equal(s.state, "analysis");
});

test("an established project with a dossier refresh pending stays on cadence", () => {
  const s = q.ritualStateFromRow(
    row({ analysis_pending: true, never_proposed: false }),
    "weekly_planning",
  );
  assert.deepEqual(plain(s), { project: "fresh-app", state: "scheduled", runAt: RUN_AT });
});

test("scrum is never gated by the dossier", () => {
  const s = q.ritualStateFromRow(row({ analysis_pending: true, never_proposed: true }), "scrum");
  assert.equal(s.state, "scheduled");
});

test("a running planning job still reads as running", () => {
  const s = q.ritualStateFromRow(
    row({ status: "running", analysis_pending: false, never_proposed: true }),
    "weekly_planning",
  );
  assert.equal(s.state, "running");
});

test("rows without the dossier fields keep the old states", () => {
  assert.equal(q.ritualStateFromRow(row(), "weekly_planning").state, "scheduled");
  assert.equal(
    q.ritualStateFromRow(row({ status: null, run_at: null, pending_sprint: 2 }), "weekly_planning")
      .state,
    "waiting",
  );
  assert.equal(
    q.ritualStateFromRow(row({ status: null, run_at: null }), "weekly_planning").state,
    "none",
  );
});

test("the web's analysis line is the scheduler's, word for word", () => {
  const scheduler = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "minions", "scheduled", "scheduler.py"),
    "utf8",
  );
  const m = scheduler.match(/ANALYSIS_WAITING_REASON = "([^"]+)"/);
  assert.ok(m, "scheduler.py defines ANALYSIS_WAITING_REASON");
  assert.equal(q.describeRitualState({ project: "p", state: "analysis" }), m[1]);
});

// ---- the Sprint board header: no placeholder sprint (#533) ------------------

const card = (overrides = {}) => ({
  type: "sprint_proposal",
  decision_status: "pending",
  sprint_number: null,
  ...overrides,
});

test("a pending dossier ask heads the board as setup, with the independent approval explained", () => {
  const h = launch.launchHeaderFor([card({ type: "dossier_merge" })]);
  assert.equal(h.label, "Setting up");
  assert.match(h.line, /without waiting/);
});

test("a decided dossier heads the board as setup without inventing a planning state", () => {
  const h = launch.launchHeaderFor([card({ type: "dossier_merge", decision_status: "approved" })]);
  assert.equal(h.label, "Setting up");
  assert.match(h.line, /Check Crew/);
});

test("no dossier yet heads the board without inventing an analysis state", () => {
  const h = launch.launchHeaderFor([card()]);
  assert.equal(h.label, "Setting up");
  assert.match(h.line, /No first sprint proposal yet/);
});

test("a numbered sprint keeps the regular header (launch header is null)", () => {
  assert.equal(launch.launchHeaderFor([card({ sprint_number: 2 })]), null);
  assert.equal(
    launch.launchHeaderFor([card({ type: "dossier_merge" }), card({ sprint_number: 1 })]),
    null,
  );
});

// ---- the surfaces use the shared derivation ---------------------------------

test("the Sprint board renders the launch header instead of a placeholder", () => {
  const board = fs.readFileSync(
    path.join(__dirname, "..", "components", "sprint", "SprintBoard.tsx"),
    "utf8",
  );
  assert.ok(!board.includes('Sprint {sprint ?? "?"}'), "no placeholder sprint number");
  assert.match(board, /launchHeaderFor\(projectCards\)/);
});

test("the dossier decision page states what the decision gates", () => {
  const page = fs.readFileSync(
    path.join(__dirname, "..", "app", "hq", "decisions", "[id]", "page.tsx"),
    "utf8",
  );
  assert.match(page, /DOSSIER_DECISION_LINE/);
  assert.match(launch.DOSSIER_DECISION_LINE, /Starting sprint work needs its own approval/);
});

test("a pending first proposal takes priority over a stale queued job", () => {
  const s = q.ritualStateFromRow(row({ pending_sprint: 1 }), "weekly_planning");
  assert.equal(s.state, "waiting");
});

test("missing launch brief supersedes the weekly slot without hiding a current attempt or proposal", () => {
  const missing = { launch_brief_missing: true, never_proposed: true };
  const state = q.ritualStateFromRow(row(missing), "weekly_planning");
  assert.equal(state.state, "launch_brief");
  assert.match(q.describeRitualState(state), /add a launch brief/);
  assert.equal(q.ritualStateFromRow(row({ ...missing, status: "running" }), "weekly_planning").state, "running");
  assert.equal(q.ritualStateFromRow(row({ ...missing, pending_sprint: 1 }), "weekly_planning").state, "waiting");
  assert.equal(q.ritualStateFromRow(row({ ...missing, launch_brief_missing: false }), "weekly_planning").state, "scheduled");
  assert.equal(q.ritualStateFromRow(row({ ...missing, never_proposed: false }), "weekly_planning").state, "scheduled");
  assert.equal(q.ritualStateFromRow(row(missing), "scrum").state, "scheduled");
});

test("the next-action query accepts both legacy and evidence-checked brief blockers", async () => {
  const onboard = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "minions", "launch", "onboard.py"),
    "utf8",
  );
  const reason = onboard.match(/MISSING_BRIEF_REASON = "([^"]+)"/)?.[1];
  const suffix = onboard.match(/MISSING_BRIEF_CHECKED_REASON = f"\{MISSING_BRIEF_REASON\}([^"]+)"/)?.[1];
  assert.ok(reason && suffix, "the Python worker's reasons can be read");
  let sql = "";
  const db = async (parts) => {
    sql = parts.join("?");
    return [row({ never_proposed: true, launch_brief_missing: true })];
  };
  const states = await q.tenantRitualStates(db, "fixture-tenant", "weekly_planning");
  assert.ok(sql.includes(`'skipped: ${reason}'`));
  assert.ok(sql.includes(`'skipped: ${reason}${suffix}'`));
  assert.equal(states[0].state, "launch_brief");
});
