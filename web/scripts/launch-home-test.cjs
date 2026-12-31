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

// #801: Home's "PRs merged" and "Done without you" read one merge read model.
const mr = load("lib/pr-verification.ts");
const NOW801 = Date.parse("2026-12-30T16:00:00Z");
const REPO = "acme/ts-tally";
const obs = (n, over = {}) => ({
  pr_url: `https://github.com/${REPO}/pull/${n}`, pr_state: "merged",
  merged_at: "2026-12-28T04:34:53Z", last_synced_at: "2026-12-29T00:00:00Z",
  flag: null, project_repo: REPO, ...over,
});
const act = (n, ts, over = {}) => ({
  ts, project: "ts-tally",
  payload: { action: "merge", outcome: "merge", shadow: false, pr_number: n,
    pr_url: `https://github.com/${REPO}/pull/${n}`, ...over },
});
const lines = (rows) => JSON.stringify(rows.map((r) => lh.ledgerLine(r)));

test("#801: the model takes the latest trustworthy observation per PR", () => {
  const m = mr.reconcileMerges([
    obs(1),
    // An unstamped crew-merge record is used only when nothing is stamped.
    obs(2, { last_synced_at: null }),
    // A newer confirmed open supersedes an older merged record.
    obs(3), obs(3, { pr_state: "open", merged_at: null, last_synced_at: "2026-12-30T00:00:00Z" }),
    // A flagged merged row is no proof; a later stamped open is the outcome.
    obs(4, { flag: "points at another repo" }), obs(4, { pr_state: "open", merged_at: null }),
    // Only an unverified record: unknown, never "not merged".
    obs(5, { flag: "points at another repo" }),
    // Malformed and future merge times are not merges.
    obs(6, { merged_at: "not a time" }), obs(7, { merged_at: "2027-01-05T00:00:00Z" }),
    // Three URL aliases of one PR are one PR.
    obs(8), obs(8, { pr_url: `https://github.com/ACME/ts-tally/pull/8/` }),
    obs(8, { pr_url: `https://github.com/acme/ts-tally/pull/8/files` }),
  ], NOW801);
  const st = (n) => m.get(`${REPO}#${n}`).state;
  assert.equal(st(1), "merged");
  assert.equal(st(2), "merged");
  assert.equal(st(3), "open");
  assert.equal(st(4), "open");
  assert.equal(st(5), "unknown");
  assert.equal(st(6), "unknown");
  assert.equal(st(7), "unknown");
  assert.equal(st(8), "merged");
  assert.equal(mr.mergeTimes(m).length, 3, "1, 2 and 8: one per PR, aliases collapsed");
});

test("#801: Done without you credits a merge only to the action that made it", () => {
  const model = mr.reconcileMerges([
    obs(9, { merged_at: "2026-12-28T04:34:53Z" }),
    obs(3, { pr_state: "open", merged_at: null }),
    obs(4, { pr_state: "closed", merged_at: null }),
    obs(11, { merged_at: "2026-12-30T15:00:00Z", last_synced_at: "2026-12-30T15:30:00Z" }), // merged 1h ago
  ], NOW801);
  const rows = lh.ledgerFrom([
    act(9, "2026-12-28T04:34:55Z", RECEIPT("2026-12-28T04:34:57Z")),
    act(9, "2026-12-28T04:34:56Z", { pr_url: `https://github.com/ACME/ts-tally/pull/9/`, ...RECEIPT("2026-12-28T04:34:58Z") }), // alias
    act(3, "2026-12-25T17:29:02Z"),
    act(4, "2026-12-25T17:00:00Z"),
    act(11, "2026-12-28T15:00:00Z"), // 48h before the merge, no receipt
    act(12, "2026-12-26T10:00:00Z"), // no sync record at all
    act(13, "not a time"),            // skipped, never the whole list
  ], model, NOW801);
  assert.equal(lines(rows), JSON.stringify([
    "Merged PR #9",
    "Tried to merge PR #3; it is still open",
    "Tried to merge PR #4; it was closed without merging",
    "PR #11 was merged; the crew's part in it is not confirmed",
    "Tried to merge PR #12; its merge is not confirmed",
  ]));
  const { done, attempts } = lh.splitLedger(rows);
  assert.equal(done.length, 1);
  assert.equal(attempts.length, 4, "attempts are listed apart, never under done");
});

// ---- #801 r2 (Dot) ----------------------------------------------------------

const RECEIPT = (at, sha = "c".repeat(40)) => ({ verified_at: at, merge_commit_sha: sha });

test("#801 r2: credit needs the crew's own merge receipt; time only corroborates", () => {
  const model = mr.reconcileMerges([
    obs(21, { merged_at: "2026-12-29T10:04:00Z", last_synced_at: "2026-12-29T11:00:00Z" }),
    obs(22, { merged_at: "2026-12-29T10:00:00Z", last_synced_at: "2026-12-29T11:00:00Z" }),
    obs(23, { merged_at: "2026-12-29T10:00:00Z", last_synced_at: "2026-12-29T11:00:00Z" }),
    obs(24, { pr_state: "open", merged_at: null }),
    obs(25, { merged_at: "2026-12-29T10:00:00Z", last_synced_at: "2026-12-29T11:00:00Z" }),
  ], NOW801);
  const rows = lh.ledgerFrom([
    // Legacy merge with no receipt, an independent merge 4 minutes later.
    act(21, "2026-12-29T10:00:00Z"),
    // An action 5 minutes after the PR merged is never the merge, receipt or not.
    act(22, "2026-12-29T10:05:00Z", RECEIPT("2026-12-29T10:05:01Z")),
    // GitHub accepted the merge, the re-read did not confirm it.
    act(23, "2026-12-29T10:00:00Z", { outcome: "merge_unverified" }),
    // A receipt the model contradicts (still open) is not credit.
    act(24, "2026-12-29T10:00:00Z", RECEIPT("2026-12-29T10:00:01Z")),
    // A receipt on the recovery path, settled_merge_state.
    act(25, "2026-12-29T09:59:30Z", { verified_at: "2026-12-29T10:00:02Z", merge_commit_sha: null, verified_via: "settled_merge_state" }),
    // An action dated in the future is skipped.
    act(26, "2027-01-02T00:00:00Z", RECEIPT("2027-01-02T00:00:01Z")),
  ], model, NOW801);
  assert.equal(lines(rows), JSON.stringify([
    "PR #21 was merged; the crew's part in it is not confirmed",
    "Tried to merge PR #22; it was already merged",
    "Tried to merge PR #23; GitHub accepted it but the merge is not confirmed",
    "Tried to merge PR #24; its merge is not confirmed",
    "Merged PR #25",
  ]));
  const { done, attempts } = lh.splitLedger(rows);
  assert.equal(JSON.stringify(done.map((r) => r.pr_number)), JSON.stringify([25]));
  assert.equal(attempts.length, 4);
  // A malformed receipt (short sha, no via) is no receipt.
  assert.equal(mr.hasMergeReceipt({ outcome: "merge", verified_at: "2026-12-29T10:00:01Z", merge_commit_sha: "abc", verified_via: null },
    Date.parse("2026-12-29T10:00:00Z"), NOW801), false);
});

test("#801 r2: stamps must be trustworthy and coherent; ties never depend on order", () => {
  const T0 = "2026-12-29T12:00:00Z";
  const m = mr.reconcileMerges([
    // A malformed or future sync stamp drops the observation (not unstamped).
    obs(31, { last_synced_at: "garbage" }),
    obs(32, { last_synced_at: "2027-03-01T00:00:00Z" }),
    // A merge time after its own sync stamp is incoherent.
    obs(33, { merged_at: "2026-12-29T13:00:00Z", last_synced_at: T0 }),
  ], NOW801);
  assert.equal(m.get(`${REPO}#31`).state, "unknown");
  assert.equal(m.get(`${REPO}#32`).state, "unknown");
  assert.equal(m.get(`${REPO}#33`).state, "unknown");
  const merged = obs(34, { merged_at: "2026-12-29T11:00:00Z", last_synced_at: T0 });
  const closed = obs(34, { pr_state: "closed", merged_at: null, last_synced_at: T0 });
  for (const order of [[merged, closed], [closed, merged]]) {
    const r = mr.reconcileMerges(order, NOW801).get(`${REPO}#34`);
    assert.equal(r.state, "unknown", "equal-stamp merged and closed contradict");
  }
});

test("#801: the ledger and the tile read the same model in real SQL (PGlite)", async (t) => {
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
    CREATE TABLE engineer_runs (tenant_id text, project text, pr_url text, pr_state text, payload jsonb);
    CREATE TABLE tenant_projects (tenant_id text, project text, manifest_json jsonb);
    INSERT INTO tenant_projects VALUES ('t1', 'ts-tally', '{"name":"ts-tally","source":{"repo":"acme/ts-tally"}}');
  `);
  const run = (tenant, n, state, payload) =>
    db.query("INSERT INTO engineer_runs VALUES ($1, 'ts-tally', $2, $3, $4)",
      [tenant, `https://github.com/${REPO}/pull/${n}`, state, JSON.stringify(payload)]);
  await run("t1", 9, "merged", { merged_at: "2026-12-28T04:34:53Z" });
  await run("t1", 3, "open", { last_synced_at: "2026-12-29T00:00:00Z" });
  await run("t1", 5, "merged", { merged_at: "garbage" }); // no cast error
  await run("t2", 3, "merged", { merged_at: "2026-12-25T18:00:00Z" }); // another tenant
  for (const [n, ts] of [[9, "2026-12-28T04:34:55Z"], [3, "2026-12-25T17:29:02Z"]]) {
    await db.query("INSERT INTO activity_log VALUES ('t1', 'ts-tally', 'autonomous_action', $1, $2)",
      [JSON.stringify(act(n, ts, n === 9 ? RECEIPT("2026-12-28T04:34:57Z") : {}).payload), ts]);
  }
  const tagged = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += "$" + i + strings[i];
    return (await db.query(text, vals)).rows;
  };
  const model = mr.reconcileMerges(await mr.loadMergeObservations(tagged, "t1"), NOW801);
  assert.equal(JSON.stringify(mr.mergeTimes(model)), JSON.stringify(["2026-12-28T04:34:53.000Z"]));
  const rows = await lh.loadLedger(tagged, "t1");
  assert.ok(rows, "the ledger loads");
  assert.equal(lines(rows), JSON.stringify(["Merged PR #9", "Tried to merge PR #3; it is still open"]));
  await db.close();
});

test("#801: the PRs merged tile names its period and the last merge", () => {
  const comp = fs.readFileSync(path.join(__dirname, "..", "components/home/AwayDigest.tsx"), "utf8");
  assert.doesNotMatch(comp, /empty="No PRs merged"/);
  assert.match(comp, /None since your last visit/);
  assert.match(comp, /None in the last 24 hours/);
  assert.match(comp, /Last merged \$\{formatLocalDate/);
  const q = fs.readFileSync(path.join(__dirname, "..", "lib/queries.ts"), "utf8");
  assert.doesNotMatch(q, /merged_at'\)::timestamptz > NOW\(\) - INTERVAL '30 days'/, "no 30-day cap or cast");
  assert.match(q, /mergeTimes\(reconcileMerges\(head\?\.merge_observations \?\? \[\]\)\)/);
});

// ---- #801 r3 (Dot) ----------------------------------------------------------

test("#801 r3: Done needs the shared model's merge and the crew's exact receipt", () => {
  const T0 = "2026-12-29T12:00:00Z";
  const model = mr.reconcileMerges([
    // Equal-stamp merged and closed: the model says unknown (the tile counts 0).
    obs(41, { merged_at: "2026-12-29T10:00:00Z", last_synced_at: T0 }),
    obs(41, { pr_state: "closed", merged_at: null, last_synced_at: T0 }),
    // Merged at 10:45, but the receipt was verified at 10:00:01.
    obs(42, { merged_at: "2026-12-29T10:45:00Z", last_synced_at: T0 }),
    obs(44, { merged_at: "2026-12-29T10:00:00Z", last_synced_at: T0 }),
  ], NOW801);
  const rows = lh.ledgerFrom([
    act(41, "2026-12-29T10:00:00Z", RECEIPT("2026-12-29T10:00:01Z")),
    act(42, "2026-12-29T10:00:00Z", RECEIPT("2026-12-29T10:00:01Z")),
    // No canonical identity at all.
    act(43, "2026-12-29T10:00:00Z", { pr_url: null, ...RECEIPT("2026-12-29T10:00:01Z") }),
    // The row's number is not its URL's number.
    act(44, "2026-12-29T09:59:58Z", { pr_number: 45, ...RECEIPT("2026-12-29T10:00:01Z") }),
    // A receipt the sync has not seen yet: pending, never Done.
    act(46, "2026-12-29T10:00:00Z", RECEIPT("2026-12-29T10:00:01Z")),
    // The one real merge: model merged, exact receipt, coherent times.
    act(44, "2026-12-29T09:59:59Z", RECEIPT("2026-12-29T10:00:01Z")),
  ], model, NOW801);
  assert.equal(lines(rows), JSON.stringify([
    "Tried to merge PR #41; its merge is not confirmed",
    "Tried to merge PR #42; its merge is not confirmed",
    "Tried to merge PR #43; its merge is not confirmed",
    "Tried to merge PR #45; its merge is not confirmed",
    "Merged PR #46; waiting for the PR sync to confirm it",
    "Merged PR #44",
  ]));
  const { done, attempts } = lh.splitLedger(rows);
  assert.equal(JSON.stringify(done.map((r) => r.pr_number)), JSON.stringify([44]));
  assert.equal(attempts.length, 5, "pending and contradicted receipts are listed apart");
  assert.equal(JSON.stringify(mr.mergeTimes(model)), JSON.stringify(["2026-12-29T10:00:00.000Z", "2026-12-29T10:45:00.000Z"]));
});
