/* eslint-disable @typescript-eslint/no-require-imports */
// "HQ has no single source of truth" — the questions-count chapter.
//
// /api/questions (listOpenQuestions) returns waiting questions PLUS
// recently settled ones (dropped / decided within 14 days; answering one
// reopens it, #287). Home counts only the waiting set (loadNeedsYou's SQL
// and waitingQuestionTotal), but the Decisions page and the crew
// QuestionsInbox counted the raw list — Home said "6 questions" while
// Decisions said "8". These tests pin every surface to the one canonical
// set (WAITING_QUESTION_STATUSES in lib/decisions-inbox) and pin the two
// deterministic-ordering fixes that rode along: the tenant lookup's
// ORDER BY (a bare LIMIT 1 can pick a different tenant row per execution)
// and the jobs panel's created_at tiebreak (batch-enqueued jobs share a
// created_at, so an untiebroken LIMIT window changes membership — and the
// panel's counts — between loads of an unchanged queue).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    console,
    process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const schemas = load("lib/schemas.ts");
const inbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const lively = load("lib/lively-home.ts", { "./failure-events": load("lib/failure-events.ts"),
  "./schemas": schemas,
  "./sentry": { checkCounts: () => ({}) },
  "./needs-you": {},
  "./decisions-inbox": inbox,
});

function question(id, status) {
  return { id, status };
}

const FIXTURE = [
  question("w-open", "open"),
  question("w-esc", "escalated"),
  question("w-asked", "asked"),
  question("s-decided", "decided"),
  question("s-dropped", "dropped"),
  question("s-answered", "answered"),
];

test("the canonical set is exactly the statuses loadNeedsYou counts", () => {
  assert.deepEqual([...inbox.WAITING_QUESTION_STATUSES].sort(), ["asked", "escalated", "open"]);
  // #789: loadNeedsYou counts through lib/questions-waiting, the one definition.
  const one = fs.readFileSync(path.join(__dirname, "../lib/questions-waiting.ts"), "utf8");
  // #804: one statement holds the counts and both kinds' pages.
  assert.equal(one.split("status IN ('open', 'escalated', 'asked')").length - 1, 1);
  // /api/questions' waiting rows use the same clause, the same priority and
  // the same page size, and are read in one snapshot with the counts.
  const queries = fs.readFileSync(path.join(__dirname, "../lib/queries.ts"), "utf8");
  assert.ok(queries.includes("(status IN ('open', 'escalated', 'asked') AND payload->>'answer' IS NULL)"));
  assert.match(one, /WAITING_ROW_LIMIT = 200;/);
  assert.match(queries, /const WAITING_PAGE = 200;/);
  const route = fs.readFileSync(path.join(__dirname, "../app/api/questions/route.ts"), "utf8");
  assert.match(route, /readOnly: true, isolationLevel: "RepeatableRead"/);
  assert.match(route, /waitingSnapshotQuery\(tx/);
  assert.match(route, /openQuestionsQuery\(tx/);
  const needsYou = fs.readFileSync(path.join(__dirname, "../lib/needs-you.ts"), "utf8");
  assert.match(needsYou, /waitingQuestionCounts\(db, tenantId\)/);
});

test("lively-home re-exports the same set object (no second definition)", () => {
  assert.equal(lively.WAITING_QUESTION_STATUSES, inbox.WAITING_QUESTION_STATUSES);
});

test("splitQuestions: settled rows are neither escalations nor waiting questions", () => {
  const { escalations, questions, settled } = inbox.splitQuestions(FIXTURE);
  assert.deepEqual(escalations.map((q) => q.id), ["w-esc"]);
  assert.deepEqual(questions.map((q) => q.id), ["w-open", "w-asked"]);
  assert.deepEqual(settled.map((q) => q.id), ["s-decided", "s-dropped", "s-answered"]);
});

test("Decisions' waiting total equals Home's waiting total for the same list", () => {
  const { escalations, questions } = inbox.splitQuestions(FIXTURE);
  assert.equal(escalations.length + questions.length, lively.waitingQuestionTotal(FIXTURE));
  assert.equal(lively.waitingQuestionTotal(FIXTURE), 3);
  // The old bug, for the record: the raw list length is not a waiting count.
  assert.notEqual(FIXTURE.length, lively.waitingQuestionTotal(FIXTURE));
});

test("both question surfaces split by the canonical set", () => {
  const crewQuestions = fs.readFileSync(
    path.join(__dirname, "../components/decisions/CrewQuestions.tsx"),
    "utf8",
  );
  assert.match(crewQuestions, /settled/);
  const inboxComponent = fs.readFileSync(
    path.join(__dirname, "../components/crew/QuestionsInbox.tsx"),
    "utf8",
  );
  assert.match(inboxComponent, /isWaitingQuestion/);
});

test("tenant resolution is deterministic (no bare LIMIT 1)", () => {
  const tenant = fs.readFileSync(path.join(__dirname, "../lib/tenant.ts"), "utf8");
  assert.match(tenant, /WHERE clerk_user_id = \$\{clerkUserId\}\s*\n\s*-- Deterministic/);
  assert.match(tenant, /ORDER BY tenant_id ASC\s*\n\s*LIMIT 1/);
});

test("jobs panel window has a deterministic order (created_at tiebreak)", () => {
  const jobQueries = fs.readFileSync(path.join(__dirname, "../lib/job-queries.ts"), "utf8");
  assert.match(jobQueries, /ORDER BY j\.created_at DESC, j\.id DESC/);
  assert.match(jobQueries, /ORDER BY d\.finished_at DESC, d\.id DESC/);
});
