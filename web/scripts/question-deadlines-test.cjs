process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Question deadlines (openspec question-deadlines D1, D2): the inbox says
// what happens if the owner stays silent, and the feed reads the sweep's moves.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const root = path.join(__dirname, "..");
const read = (f) => fs.readFileSync(path.join(root, f), "utf8");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, Date, Number, String, JSON, console, process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const stub = new Proxy({}, { get: () => () => ({}) });
const inbox = load("components/crew/QuestionsInbox.tsx", {
    "@/lib/time-format": load("lib/time-format.ts"),
    "@/lib/kickoff-question": load("lib/kickoff-question.ts"),
    "@/lib/decisions-inbox": load("lib/decisions-inbox.ts", {
      "./schemas": load("lib/schemas.ts"),
    }),
    "@/lib/question-asker": load("lib/question-asker.ts", {
      "./generated/role-teams.json": { default: require("../lib/generated/role-teams.json") },
    }),
  react: { useState: () => ["", () => {}] },
  "next/link": { __esModule: true, default: () => null },
  "@tanstack/react-query": stub,
  "react/jsx-runtime": { jsx: () => null, jsxs: () => null, Fragment: null },
});
const roles = load("lib/roles.ts");
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": ep });

const NOW = new Date("2026-12-10T12:00:00Z");
const base = { id: "q1", project: "demo-site", question: "Which flow ships first?", status: "asked" };

test("before the PO asks there is no clock", () => {
  assert.equal(inbox.questionClock({ ...base, status: "escalated", decide_at: null }, NOW), null);
});

test("the PO's deadline is shown as a day", () => {
  const s = inbox.questionClock({ ...base, decide_at: "2026-12-14T12:00:00Z", authority: "po" }, NOW);
  assert.match(s, /Product Owner decides on Mon, Dec 14 unless you answer/);
});

test("high risk says only the owner decides and when it drops", () => {
  const q = { ...base, decide_at: "2026-12-14T12:00:00Z", authority: "owner", risk: "high" };
  assert.match(inbox.questionClock(q, NOW), /only you can decide\. Dropped on Mon, Dec 14/);
  assert.match(inbox.questionClock({ ...q, decide_at: "2026-12-09T12:00:00Z" }, NOW), /dropped on the next sweep/);
});

test("a dropped question explains itself and invites a reopen", () => {
  const s = inbox.questionClock({ ...base, status: "dropped", dropped_reason: "high risk; no answer by Mon Dec 14" }, NOW);
  assert.match(s, /^Dropped: high risk; no answer by Mon Dec 14\. Answer it to reopen\.$/);
});

function ev(event, payload) {
  return {
    id: 1, ts: "2026-12-10T12:00:00Z", event, project: "demo-site", role: null,
    decision_id: null, crew: "questions", run_id: "question-q1", error: null,
    payload: { question: "Which flow ships first?", ...payload },
  };
}

test("the feed reads each sweep move", () => {
  assert.match(renderer.describe(ev("question_asked", { authority: "po" })), /The PO asked the owner: "Which flow ships first\?"/);
  assert.match(renderer.describe(ev("question_asked", { authority: "owner" })), /High-risk question for the owner/);
  assert.match(renderer.describe(ev("question_nudged", {})), /reminded the owner/);
  assert.match(renderer.describe(ev("question_withdrawn", { reason: "PR merged" })), /moot \(PR merged\)/);
  assert.match(renderer.describe(ev("question_judgment_queued", {})), /the PO will decide/);
  assert.match(renderer.describe(ev("question_dropped", { reason: "high risk" })), /Dropped with no answer \(high risk\)/);
});

test("the judged meeting is a three-seat ritual in Meetings", () => {
  const rituals = load("lib/meetings/rituals.ts");
  const r = rituals.ritualFor("judgment");
  assert.equal(r.label, "PO judgment");
  assert.equal(r.multi_agent, true);
  assert.deepEqual(Object.keys(r.seat_layout).sort(), ["devils_advocate", "principal_engineer", "product_owner"]);
});

test("a crew decision says who decided and invites an override", () => {
  const q = { ...base, status: "decided", decision: "Ship email first", decided_by: "cto" };
  assert.equal(inbox.questionClock(q, NOW), "The CTO decided: Ship email first. Answer to override it.");
  assert.match(inbox.questionClock({ ...q, decided_by: "product_owner" }, NOW), /^The Product Owner decided/);
  assert.equal(inbox.answerLabel(q), "override");
  assert.equal(inbox.answerLabel({ ...q, status: "dropped" }), "reopen");
  assert.equal(inbox.answerLabel({ ...q, status: "asked" }), "answer");
});

// D7: the inbox shows risk, who holds the question, and reminders sent.
test("question facts name risk, holder and reminders", () => {
  assert.deepEqual(
    [...inbox.questionFacts({ ...base, risk: "high", authority: "owner", nudges_sent: 2 })],
    ["high risk", "only you decide", "reminded 2×"],
  );
  assert.deepEqual([...inbox.questionFacts({ ...base, risk: "low", authority: "po", nudges_sent: 0 })], ["low risk"]);
  assert.deepEqual([...inbox.questionFacts(base)], []);
});
