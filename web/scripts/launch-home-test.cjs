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
    exports: mod, Date, console, Promise, Map, Set, JSON, Number, Array, require,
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
  // First-user test M3: one approved sprint is sprint 1, under way; not "sprint 2".
  assert.match(lh.launchLine(row({ sprints_approved: 1 })), /Launch sprint 1 of 3 is under way; sprint 2 is planned when it ends/);
  assert.match(lh.launchLine(row()), /sprint 1 of 3.*not been approved yet/);
  assert.match(lh.launchLine(row({ launch_mode: "off" })), /off/);
  assert.match(lh.launchLine(row({ sprints_approved: 3 })), /finished/);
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
    assert.equal(await lh.loadReviewQueue(db, "t1"), null);
    assert.equal(await lh.loadLaunchProgress(db, "t1"), null);
  } finally {
    console.error = log;
  }
});

test("the queue and progress reads are scoped to the tenant on every table", async () => {
  const q1 = fakeDb([[]]);
  await lh.loadReviewQueue(q1.db, "t1");
  const text = q1.calls[0].text;
  assert.equal((text.match(/tenant_id = \?/g) ?? []).length, 3); // engineer_runs, decisions, tasks
  const p = fakeDb([[{ project: "p", name: "p", launch_mode: null, extended: null, budget: "20" }], [], []]);
  const rows = await lh.loadLaunchProgress(p.db, "t1");
  assert.equal(rows[0].budget_usd, 20);
  assert.equal(rows[0].launch_mode, "auto");
  for (const c of p.calls) assert.match(c.text, /tenant_id = \?/);
});
