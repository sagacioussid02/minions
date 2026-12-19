/* eslint-disable @typescript-eslint/no-require-imports */
// project-direction C: a question says who asks. A crew member by name, role
// and team; a system process as "Raised by the system", never as a person.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const roleTeams = require("../lib/generated/role-teams.json");

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    require: (name) => (name === "./generated/role-teams.json" ? roleTeams : require(name)),
  });
  return exports;
}

const { askerOf } = load("lib/question-asker.ts");

test("a crew member is named, with role and team", () => {
  const a = askerOf("product_owner", "Maya");
  assert.equal(a.kind, "crew");
  assert.equal(a.line, "Maya · Product Owner, Project team asks");
});

test("no roster name falls back to the role", () => {
  assert.equal(askerOf("cto", null).line, "CTO, Leadership asks");
  assert.equal(askerOf("manager", "  ").line, "Engineering Manager, Project team asks");
});

test("a system process is never shown as a person", () => {
  const a = askerOf("pr_review_loop", "Maya");
  assert.equal(a.kind, "system");
  assert.equal(a.line, "Raised by the system · PR review");
  assert.equal(askerOf("brand_new_sweep").line, "Raised by the system · brand new sweep");
});

test("the inbox renders the asker line, why and the default", () => {
  const src = fs.readFileSync(path.join(__dirname, "../components/crew/QuestionsInbox.tsx"), "utf8");
  assert.match(src, /<AskerLine q=\{q\} \/>/);
  assert.match(src, /Why: \{q\.why\}/);
  assert.match(src, /If you don&apos;t answer: \{q\.default_answer\}/);
  assert.doesNotMatch(src, /asker_role\.replace/);
});

test("the questions query reads the roster name tenant-scoped", () => {
  const src = fs.readFileSync(path.join(__dirname, "../lib/queries.ts"), "utf8");
  assert.match(src, /ap\.tenant_id = \$\{tid\} AND ap\.agent_id = questions\.payload->>'asker_agent_id'/);
});

test("a direction question's clock says the crew goes ahead on its default", () => {
  const src = fs.readFileSync(path.join(__dirname, "../components/crew/QuestionsInbox.tsx"), "utf8");
  assert.match(src, /if \(q\.direction_id\) \{/);
  assert.match(src, /the crew goes ahead on its default unless you answer/);
  const queries = fs.readFileSync(path.join(__dirname, "../lib/queries.ts"), "utf8");
  assert.match(queries, /payload->>'direction_id' AS direction_id/);
});
