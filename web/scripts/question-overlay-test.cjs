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

test("loads only the tenant's waiting, unanswered questions (the one definition, #789)", async () => {
  let text = "";
  let values = [];
  const db = async (strings, ...v) => {
    text = strings.join("?");
    values = v;
    return [{ id: "1", project: "p", status: "escalated", payload: JSON.stringify({ question: "Q", why: "W", default_answer: "D" }) }];
  };
  const out = await ov.loadWaiting(db, "t-1");
  // The same set Home counts: open, asked or escalated (#789).
  assert.match(text, /status IN \('open', 'escalated', 'asked'\)/);
  assert.match(text, /payload->>'answer' IS NULL/);
  assert.equal(values[0], "t-1");
  assert.equal(out[0].default_answer, "D");
  assert.equal(out[0].blocks, "nothing");
});

test("the overlay's 1 of N is Home's count, merge prompts apart (#789)", () => {
  const counts = { total: 33, readyToMerge: 6, nextDecide: null, highRisk: 0, nextDrop: null };
  assert.equal(ov.positionWords({ kind: null }, counts), "1 of 33 questions");
  assert.equal(ov.positionWords({ kind: "merge_pr" }, counts), "1 of 6 PRs ready to merge");
  assert.equal(ov.positionWords({ kind: null }, { ...counts, total: 1 }), null);
  assert.equal(ov.positionWords({ kind: null }, null), null);
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /1 of \{shown\.length\}/);
});

test("the overlay is non-modal and mounted on every HQ page", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /aria-modal|role="dialog"|inset-0/);
  assert.match(comp, /Go with the default/);
  assert.match(comp, /Not now/);
  const layout = fs.readFileSync(path.join(WEB, "app/hq/layout.tsx"), "utf8");
  assert.match(layout, /<QuestionOverlay \/>/);
});
