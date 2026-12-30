/* eslint-disable @typescript-eslint/no-require-imports */
// Launch on Home (openspec always-busy-crew, task 9): progress, queue order, ledger.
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
  vm.runInNewContext(compiled, {
    exports: mod, Date, console, Promise, Map, Set, JSON, Number, Array, require: name => name === "./pr-verification" ? load("lib/pr-verification.ts") : require(name),
  });
  return mod;
}

const lh = load("lib/launch-home.ts");
const row = (over = {}) => ({
  project: "p", name: "p", sprints_approved: 0, launch_mode: "auto", extended: false,
  budget_usd: null, held: false, hold_question: null, ...over,
});

test("launch position counts approved sprints, and says when launch is off or over", () => {
  assert.equal(lh.launchPosition(row()).state, "planning");
  assert.equal(lh.launchPosition(row()).sprint, 1);
  const two = lh.launchPosition(row({ sprints_approved: 2 }));
  assert.equal(two.state, "running");
  assert.equal(two.sprint, 3);
  assert.equal(two.of, 3);
  assert.equal(lh.launchPosition(row({ sprints_approved: 3 })).state, "over");
  assert.equal(lh.launchPosition(row({ sprints_approved: 3, extended: true })).state, "running");
  assert.equal(lh.launchPosition(row({ sprints_approved: 4, extended: true })).state, "over");
  assert.equal(lh.launchPosition(row({ sprints_approved: 1, launch_mode: "off" })).state, "off");
});

test("the launch line is plain and never claims a sprint that has not started", () => {
  // First-user test M3: one approved sprint is sprint 1; not "sprint 2".
  const one = (state) => row({ sprints_approved: 1, sprints: [{ number: 1, state }] });
  assert.equal(lh.launchLine(one("running")), "Launch sprint 1 of 3 is under way. Sprint 2 has not been planned yet.");
  assert.match(lh.launchLine(row()), /sprint 1 of 3.*not been approved yet/);
  assert.match(lh.launchLine(row({ launch_mode: "off" })), /off/);
});

// Review of #602, finding 4: approval is not running, and running is not done.
test("one approved sprint the crew never started says so", () => {
  const line = lh.launchLine(row({ sprints_approved: 1, sprints: [{ number: 1, state: "approved" }] }));
  assert.equal(line, "Launch sprint 1 of 3 is approved, and the crew has not started it yet. Sprint 2 has not been planned yet.");
  assert.doesNotMatch(line, /under way/);
});

test("three approved sprints with nothing merged is not 'finished'", () => {
  const sprints = [1, 2, 3].map((number) => ({ number, state: number === 3 ? "approved" : "running" }));
  const line = lh.launchLine(row({ sprints_approved: 3, sprints }));
  assert.doesNotMatch(line, /finished/i);
  assert.equal(
    line,
    "All 3 launch sprints are approved, so launch planning has ended; none is done yet. Sprint 3 is approved, and the crew has not started it yet.",
  );
  const done = [1, 2, 3].map((number) => ({ number, state: "done" }));
  assert.match(lh.launchLine(row({ sprints_approved: 3, sprints: done })), /^Launch finished: all 3 launch sprints are done and their work is merged/);
});

test("a sprint's state comes from its decisions and runs", () => {
  assert.equal(lh.sprintState({ decisions: 2, not_started: 2, open_prs: 0, merged: 0 }), "approved");
  assert.equal(lh.sprintState({ decisions: 2, not_started: 1, open_prs: 0, merged: 1 }), "running");
  assert.equal(lh.sprintState({ decisions: 2, not_started: 0, open_prs: 1, merged: 1 }), "running");
  assert.equal(lh.sprintState({ decisions: 2, not_started: 0, open_prs: 0, merged: 0 }), "idle");
  assert.equal(lh.sprintState({ decisions: 2, not_started: 0, open_prs: 0, merged: 2 }), "done");
});

test("the progress read counts sprints by the planner's rule, in real SQL (PGlite)", async (t) => {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE tenant_projects (tenant_id text, project text, manifest_json jsonb, created_at timestamptz DEFAULT now());
    CREATE TABLE decisions (id uuid, tenant_id text, project text, status text, sprint_number int, type text, payload jsonb);
    CREATE TABLE engineer_runs (decision_id text, tenant_id text, pr_url text, pr_state text);
    CREATE TABLE activity_log (tenant_id text, project text, event text, payload jsonb, ts timestamptz);
  `);
  await db.query(`INSERT INTO tenant_projects (tenant_id, project, manifest_json) VALUES
    ('t1', 'a', '{"name":"a","launch_eligible":"true"}'),
    ('t1', 'b', '{"name":"b","launch_eligible":"true"}')`);
  const d = (id, project, status, sprint, type = "sprint", summary = "Sprint") =>
    db.query("INSERT INTO decisions VALUES ($1, 't1', $2, $3, $4, $5, $6)", [id, project, status, sprint, type, JSON.stringify({ summary })]);
  // a: one approved sprint, never dispatched, split into two decisions.
  await d("00000000-0000-4000-8000-000000000001", "a", "approved", 1);
  await d("00000000-0000-4000-8000-000000000002", "a", "approved", 1);
  await d("00000000-0000-4000-8000-000000000003", "a", "approved", 2, "dossier_merge");
  await d("00000000-0000-4000-8000-000000000004", "a", "approved", 3, "sprint", "[DRY RUN] x");
  // b: three approved sprints, work open, nothing merged.
  for (const n of [1, 2, 3]) await d(`00000000-0000-4000-8000-00000000001${n}`, "b", n === 3 ? "approved" : "executed", n);
  await db.query("INSERT INTO engineer_runs VALUES ('00000000-0000-4000-8000-000000000011', 't1', 'https://x/pull/1', 'open')");
  await db.query("INSERT INTO engineer_runs VALUES ('00000000-0000-4000-8000-000000000012', 't1', 'https://x/pull/2', 'open')");
  const tagged = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += `$${i}` + strings[i];
    return (await db.query(text, vals)).rows;
  };
  const rows = await lh.loadLaunchProgress(tagged, "t1");
  const a = rows.find((r) => r.project === "a");
  const b = rows.find((r) => r.project === "b");
  assert.equal(a.sprints_approved, 1, "a split sprint counts once; dossier merges and dry runs never");
  assert.match(lh.launchLine(a), /is approved, and the crew has not started it yet/);
  assert.equal(b.sprints_approved, 3);
  assert.doesNotMatch(lh.launchLine(b), /finished/i);
  assert.match(lh.launchLine(b), /none is done yet/);
  await db.close();
});

const q = (over = {}) => ({
  project: "p", pr_url: "https://x/pull/1", pr_number: 1, title: "t", wave: 1, risk: "low",
  opened_at: "2026-12-10T00:00:00Z", review_status: null, ci: null, blocked_reason: null, ...over,
});

test("the review queue is ordered by wave, then risk (high first), then age", () => {
  const items = [
    q({ pr_url: "a", wave: 2, risk: "high" }),
    q({ pr_url: "b", wave: 1, risk: "low", opened_at: "2026-12-12T00:00:00Z" }),
    q({ pr_url: "c", wave: 1, risk: "low", opened_at: "2026-12-11T00:00:00Z" }),
    q({ pr_url: "d", wave: 1, risk: "high" }),
    q({ pr_url: "e", wave: null, risk: "high" }),
    q({ pr_url: "f", wave: 1, risk: null }),
  ];
  assert.deepEqual(Array.from(lh.orderReviewQueue(items).map((i) => i.pr_url)), ["d", "c", "b", "f", "a", "e"]);
  // the input is not reordered in place
  assert.equal(items[0].pr_url, "a");
});

test("a later wave says it is waiting for the earlier wave to merge", () => {
  const items = [q({ pr_url: "a", wave: 1 }), q({ pr_url: "b", wave: 2 }), q({ pr_url: "c", project: "other", wave: 2 })];
  const held = lh.heldWaves(items);
  assert.equal(lh.queueNote(items[1], held), "Wave 2 is waiting for wave 1 to merge.");
  assert.equal(lh.queueNote(items[0], held), "");
  assert.equal(lh.queueNote(items[2], held), ""); // another project's waves do not hold it
  assert.equal(lh.queueNote(q({ ci: "failure" }), held), "CI is failing.");
  assert.equal(lh.queueNote(q({ blocked_reason: "needs the owner" }), held), "needs the owner");
});

const led = (over = {}) => ({
  at: "2026-12-20T10:00:00Z", project: "p", action: "merge", outcome: "merge", shadow: false,
  pr_number: 7, pr_url: "u", risk: "low", gates: [], undo: null, error: null, ...over,
});

test("the ledger separates what was done from what shadow mode only recorded", () => {
  const split = lh.splitLedger([led(), led({ shadow: true, outcome: "would_merge" })]);
  assert.equal(split.done.length, 1);
  assert.equal(split.shadow.length, 1);
  assert.equal(lh.ledgerLine(led()), "Merged PR #7");
  assert.equal(lh.ledgerLine(led({ shadow: true })), "Would have merged PR #7");
  assert.equal(lh.ledgerLine(led({ action: "conflict_resolution" })), "Resolved the conflict on PR #7");
  assert.equal(
    lh.ledgerLine(led({ action: "conflict_resolution", shadow: true, pr_number: null })),
    "Would have resolved the conflict on a PR",
  );
});

function fakeDb(rowsByCall) {
  const calls = [];
  const db = (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return Promise.resolve(rowsByCall.shift() ?? []);
  };
  return { db, calls };
}

test("the ledger read is scoped to the tenant and keeps only what the crew did or would have done", async () => {
  const { db, calls } = fakeDb([
    [
      { ts: "2026-12-20T10:00:00Z", project: "p", payload: { action: "merge", outcome: "merge", shadow: false, pr_number: 7, gates: [{ gate: "risk", passed: true, detail: "low" }], undo: "Revert it" } },
      { ts: "2026-12-20T09:00:00Z", project: "p", payload: { action: "merge", outcome: "left_for_owner", shadow: true } },
      { ts: "2026-12-20T08:00:00Z", project: "p", payload: { action: "conflict_resolution", outcome: "would_resolve", shadow: true } },
    ],
  ]);
  const out = await lh.loadLedger(db, "t1");
  assert.equal(out.length, 2);
  assert.equal(out[0].gates[0].gate, "risk");
  assert.equal(out[0].undo, "Revert it");
  assert.match(calls[0].text, /tenant_id = \?/);
  assert.ok(calls[0].values.includes("t1"));
});

test("an unreadable table gives null, not an empty list that looks like nothing happened", async () => {
  const db = () => Promise.reject(new Error("down"));
  const log = console.error;
  console.error = () => {};
  try {
    assert.equal(await lh.loadLedger(db, "t1"), null);
    assert.equal(await lh.loadReviewQueue(db, "t1", []), null);
    assert.equal(await lh.loadLaunchProgress(db, "t1"), null);
  } finally {
    console.error = log;
  }
});

test("the queue and progress reads are scoped to the tenant on every table", async () => {
  const q1 = fakeDb([[]]);
  await lh.loadReviewQueue(q1.db, "t1", []);
  const text = q1.calls[0].text;
  assert.equal((text.match(/tenant_id = \?/g) ?? []).length, 3); // engineer_runs, decisions, tasks
  const p = fakeDb([[{ project: "p", name: "p", launch_mode: null, extended: null, budget: "20" }], [], []]);
  const rows = await lh.loadLaunchProgress(p.db, "t1");
  assert.equal(rows[0].budget_usd, 20);
  assert.equal(rows[0].launch_mode, "auto");
  for (const c of p.calls) assert.match(c.text, /tenant_id = \?/);
});


test("#793 review queue is the distinct confirmed implementation subset", async () => {
  const run = (pr_url) => ({ project: "p", pr_url, completed_at: null, risk: "low", wave: "1", title: "not GitHub title" });
  const q = fakeDb([[run("https://github.com/a/r/pull/7"), run("https://github.com/A/R/pull/7"), run("https://github.com/a/r/pull/8"), run("https://github.com/a/r/pull/9")]]);
  const prs = [{project:"p", prUrl:"https://github.com/a/r/pull/7", kind:"implementation", syncConfirmed:true, title:"Actual PR title"},
    {project:"p", prUrl:"https://github.com/a/r/pull/8", kind:"dossier", syncConfirmed:true},
    {project:"p", prUrl:"https://github.com/a/r/pull/9", kind:"implementation", syncConfirmed:false}];
  const rows = await lh.loadReviewQueue(q.db, "t1", prs);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].title, "Actual PR title");
});

// #801: Home's "PRs merged" and "Done without you" read the same merge records.
test("a merge the PR sync never recorded reads as an attempt, not as merged (#801)", () => {
  assert.equal(lh.ledgerLine(led({ merged_at: "2026-12-28T07:29:54Z" })), "Merged PR #7");
  assert.equal(lh.ledgerLine(led({ merged_at: null })), "Tried to merge PR #7; it is not merged");
  assert.equal(lh.ledgerLine(led({ shadow: true, merged_at: null })), "Would have merged PR #7");
  assert.equal(lh.lastMergedAt(["2026-12-26T00:00:00Z", "2026-12-28T07:29:54Z", "bad"]), "2026-12-28T07:29:54.000Z");
  assert.equal(lh.lastMergedAt([]), null);
});

test("the ledger joins each merge to the PR sync's own merge record, in real SQL (PGlite, #801)", async (t) => {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE activity_log (tenant_id text, project text, event text, payload jsonb, ts timestamptz);
    CREATE TABLE engineer_runs (tenant_id text, pr_url text, pr_state text, payload jsonb);
  `);
  const act = (pr, ts, extra = {}) =>
    db.query("INSERT INTO activity_log VALUES ('t1', 'ts-tally', 'autonomous_action', $1, $2)", [
      JSON.stringify({ action: "merge", outcome: "merge", shadow: false, pr_number: pr, pr_url: `https://github.com/o/r/pull/${pr}`, ...extra }),
      ts,
    ]);
  await act(9, "2026-12-28T04:34:53Z");
  await act(3, "2026-12-25T17:29:02Z"); // the merge GitHub then refused
  await act(5, "2026-12-25T17:28:25Z");
  await db.query("INSERT INTO engineer_runs VALUES ('t1', 'https://github.com/o/r/pull/9', 'merged', $1)", [JSON.stringify({ merged_at: "2026-12-28T04:34:53.097Z" })]);
  await db.query("INSERT INTO engineer_runs VALUES ('t1', 'https://github.com/o/r/pull/3', 'open', '{}')");
  await db.query("INSERT INTO engineer_runs VALUES ('t1', 'https://github.com/o/r/pull/5', 'merged', $1)", [JSON.stringify({ merged_at: "2026-12-25T17:28:35.639Z" })]);
  // Another tenant's merge record for the same URL never counts here.
  await db.query("INSERT INTO engineer_runs VALUES ('t2', 'https://github.com/o/r/pull/3', 'merged', $1)", [JSON.stringify({ merged_at: "2026-12-25T18:00:00Z" })]);
  const tagged = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += `$${i}` + strings[i];
    return (await db.query(text, vals)).rows;
  };
  const rows = await lh.loadLedger(tagged, "t1");
  assert.equal(JSON.stringify(rows.map((r) => lh.ledgerLine(r))), JSON.stringify([
    "Merged PR #9",
    "Tried to merge PR #3; it is not merged",
    "Merged PR #5",
  ]));
  assert.equal(rows[0].merged_at, "2026-12-28T04:34:53.097Z");
  await db.close();
});

test("the PRs merged tile names its period and the last merge (#801)", () => {
  const comp = fs.readFileSync(path.join(__dirname, "..", "components/home/AwayDigest.tsx"), "utf8");
  assert.doesNotMatch(comp, /empty="No PRs merged"/);
  assert.match(comp, /None since your last visit/);
  assert.match(comp, /None in the last 24 hours/);
  assert.match(comp, /Last merged \$\{formatLocalDate/);
});
