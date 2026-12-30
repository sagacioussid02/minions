/* eslint-disable @typescript-eslint/no-require-imports */
// question-overlays task 3: the overlay shows the owner's waiting questions,
// nearest deadline first, each with what it holds up.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, JSON, Math, Object, Map, Set, Date, Number, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}
const ov = load("lib/question-overlay.ts", { "./questions-waiting": load("lib/questions-waiting.ts") });
const qw = load("lib/questions-waiting.ts");

test("blocksOf: stored scope first, else derived like Python", () => {
  assert.equal(ov.blocksOf({ blocks: "pr:u", related_pr_url: "v" }), "pr:u");
  assert.equal(ov.blocksOf({ kind: "sprint_goal", goal_sprint: 4 }), "sprint_goal:4");
  assert.equal(ov.blocksOf({ direction_id: "d" }), "direction:d");
  assert.equal(ov.blocksOf({ related_pr_url: "u", related_decision_id: "x" }), "pr:u");
  assert.equal(ov.blocksOf({ related_decision_id: "x" }), "decision:x");
  assert.equal(ov.blocksOf({}), "nothing");
});

test("what waits is said in words", () => {
  assert.match(ov.blocksWords("pr:https://github.com/o/r/pull/21"), /Pull request #21 does not merge/);
  assert.match(ov.blocksWords("sprint_goal:5"), /sprint 5 waits; planning goes on/);
  assert.match(ov.blocksWords("direction:x"), /sprints go on/);
  assert.match(ov.blocksWords("nothing"), /carries on/);
});

const q = (id, decide_at, created_at = "2026-12-01T00:00:00Z") =>
  ov.toWaiting({ id, project: "p", status: "asked", payload: { question: id, decide_at, created_at } });

test("nearest deadline first, none last", () => {
  const out = ov.orderWaiting([q("c", null), q("b", "2026-12-20T00:00:00Z"), q("a", "2026-12-19T00:00:00Z")]);
  assert.equal(out.map((x) => x.id).join(), "a,b,c");
});

test("Not now hides it for the session only", () => {
  const all = [q("a", null), q("b", null)];
  assert.equal(ov.visible(all, ["a"]).map((x) => x.id).join(), "b");
});

const snapshotRow = (over = {}) => ({
  total: 1, next_decide: null, high_risk: 0, next_drop: null, merge_requests: 1,
  question_rows: [{ id: "1", project: "p", status: "escalated", created_at: "2026-12-01T00:00:00Z",
    payload: JSON.stringify({ question: "Q", why: "W", default_answer: "D" }),
    cursor: "infinity|2026-12-01T00:00:00.000000Z|1" }],
  question_after: 1,
  merge_rows: [{ id: "2", project: "p", status: "asked", created_at: "2026-12-02T00:00:00Z",
    payload: { question: "Merge?", kind: "merge_pr", decide_at: "2026-12-20T00:00:00Z" },
    cursor: "2026-12-20T00:00:00.000000Z|2026-12-02T00:00:00.000000Z|2" }],
  merge_after: 1,
  ...over,
});

test("loads only the tenant's waiting, unanswered questions, counts and rows in one statement (#789, #804)", async () => {
  const texts = [];
  let values = [];
  const db = async (strings, ...v) => {
    texts.push(strings.join("?"));
    values = v;
    return [snapshotRow()];
  };
  const out = await ov.loadWaiting(db, "t-1");
  assert.equal(texts.length, 1); // one snapshot, never a count and a list read apart
  assert.match(texts[0], /status IN \('open', 'escalated', 'asked'\)/);
  assert.match(texts[0], /payload->>'answer' IS NULL/);
  assert.equal(values[0], "t-1");
  // One priority across both kinds: the merge request's deadline comes first.
  assert.equal(out.questions.map((q) => q.id).join(), "2,1");
  assert.equal(out.questions[1].default_answer, "D");
  assert.equal(out.questions[1].blocks, "nothing");
  assert.equal(out.counts.mergeRequests, 1);
  assert.equal(JSON.stringify(out.remaining), JSON.stringify({ questions: 0, merges: 0 }));
});

test("a kind past the page says how many more wait and where to continue (#804)", async () => {
  const db = async () => [snapshotRow({ total: 201, question_after: 201 })];
  const out = await ov.loadWaiting(db, "t-1");
  assert.equal(out.remaining.questions, 200);
  assert.equal(out.next.questions, "infinity|2026-12-01T00:00:00.000000Z|1");
  assert.equal(out.next.merges, null);
  // A continuation passes the cursor apart into the keyset predicate.
  let values = [];
  await ov.loadWaiting(async (s, ...v) => { values = v; return [snapshotRow()]; }, "t-1", { questions: out.next.questions });
  assert.ok(values.includes("2026-12-01T00:00:00.000000Z"));
  assert.ok(values.includes("infinity"));
});

test("the overlay's 1 of N is Home's count, merge requests apart (#789)", () => {
  const counts = { total: 33, mergeRequests: 6, nextDecide: null, highRisk: 0, nextDrop: null };
  assert.equal(ov.positionWords({ kind: null }, counts), "1 of 33 questions");
  assert.equal(ov.positionWords({ kind: "merge_pr" }, counts), "1 of 6 merge requests");
  assert.equal(ov.positionWords({ kind: null }, { ...counts, total: 1 }), null);
  assert.equal(ov.positionWords({ kind: null }, null), null);
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /1 of \{shown\.length\}/);
  assert.doesNotMatch(comp, /ready (for you )?to merge/);
});

test("the overlay reads again after an answer and never guesses a count (#804)", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /Math\.max\(/); // no local decrement
  assert.match(comp, /await load\(null\)/); // a fresh snapshot after answering
  assert.match(comp, /shown\.length === 0 && remaining > 0/); // next page when the held rows run out
});

test("the overlay is non-modal and mounted on every HQ page", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /aria-modal|role="dialog"|inset-0/);
  assert.match(comp, /Go with the default/);
  assert.match(comp, /Not now/);
  const layout = fs.readFileSync(path.join(WEB, "app/hq/layout.tsx"), "utf8");
  assert.match(layout, /<QuestionOverlay \/>/);
});

test("cursors parse only in the one format, and order as the SQL does (#804)", () => {
  assert.equal(JSON.stringify(qw.parseCursor("infinity|2026-12-01T00:00:00.000000Z|ab-1")),
    JSON.stringify({ k: "infinity", c: "2026-12-01T00:00:00.000000Z", id: "ab-1" }));
  for (const bad of ["", "x", "a|b|c", "infinity|infinity|1", "2026-12-01|2026-12-01T00:00:00.000000Z|1",
    "infinity|2026-12-01T00:00:00.000000Z|1;drop", "infinity|2026-12-01T00:00:00.000000Z|1|2"]) {
    assert.equal(qw.parseCursor(bad), null, bad);
  }
  const rows = ["infinity|2026-12-01T00:00:00.000000Z|b", "2026-12-31T00:00:00.000000Z|2026-12-02T00:00:00.000000Z|z",
    "infinity|2026-12-01T00:00:00.000000Z|a", "2026-12-20T00:00:00.000000Z|2026-12-03T00:00:00.000000Z|y"]
    .map((cursor) => ({ cursor }));
  assert.equal([...rows].sort(qw.byPriority).map((r) => r.cursor.slice(-1)).join(""), "yzab");
  assert.equal(qw.countWords({ total: 1, mergeRequests: 2 }), "1 question waiting on you · 2 merge requests waiting on you");
});
