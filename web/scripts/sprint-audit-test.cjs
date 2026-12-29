/* eslint-disable @typescript-eslint/no-require-imports */
// sprint-audit task 5: the verdicts the Python audit writes, read and shown
// on the Sprint board and the project page from the same rows.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
const read = (f) => fs.readFileSync(path.join(WEB, f), "utf8");

function load(file) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, Date, JSON, Number, Array, String, Set });
  return mod;
}

const audit = load("lib/sprint-audit.ts");
const ROW = {
  decision_id: "d-4",
  sprint_number: 4,
  verdict: "thin",
  reasons: JSON.stringify([
    { code: "few_tasks_shipped", text: "1 of 3 planned tasks shipped a meaningful change.", prs: [7] },
    { code: "untraced", text: "#15 does not belong to any task of this sprint.", prs: [15] },
  ]),
  closed_by: "next_plan_approved",
  created_at: new Date("2026-12-17T12:00:00Z"),
};

test("a stored row becomes what the UI shows", () => {
  const v = audit.toAuditView(ROW);
  assert.equal(v.verdict, "thin");
  assert.equal(v.reasons.length, 2);
  assert.equal(v.reasons[1].prs[0], 15);
  assert.equal(v.created_at, "2026-12-17T12:00:00.000Z");
  assert.equal(audit.auditLine(v), "Sprint 4 was judged thin (closed when the next plan was approved).");
});

test("malformed rows are dropped, never guessed", () => {
  assert.equal(audit.toAuditView({ ...ROW, verdict: "great" }), null);
  const v = audit.toAuditView({ ...ROW, reasons: "not json" });
  assert.equal(v.reasons.length, 0);
});

test("reads are tenant scoped and keyed by sprint decision", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [ROW, { ...ROW, decision_id: "d-5", verdict: "bogus" }];
  };
  const byDecision = await audit.loadSprintAudits(db, "tenant-a", "demo");
  assert.deepEqual(Object.keys(byDecision), ["d-4"]);
  assert.match(calls[0].text, /FROM sprint_audits\s+WHERE tenant_id = \?/);
  assert.equal(calls[0].values[0], "tenant-a");
  const last = await audit.lastSprintAudit(db, "tenant-a", "demo");
  assert.equal(last.decision_id, "d-4");
  assert.match(calls[1].text, /WHERE tenant_id = \? AND project = \?/);
});

test("the board and the project page show the verdict from the same rows", () => {
  const page = read("app/hq/sprint/page.tsx");
  assert.match(page, /const tenantId = tenant\.tenant_id/);
  assert.match(page, /loadSprintAudits\(sql\(\), tenantId, project\)/);
  assert.match(page, /initialAudits=\{audits\}/);
  const board = read("components/sprint/SprintBoard.tsx");
  assert.match(board, /<SprintAuditsProvider audits=\{initialAudits\}>/);
  assert.match(board, /<AuditChip\s+decisionId=\{card\.decision_id\}/);
  const project = read("app/hq/projects/[slug]/page.tsx");
  assert.match(project, /lastSprintAudit\(db, tenant\.tenant_id, project\.name\)/);
  assert.match(project, /<AuditDetails audit=\{lastAudit\}/);
  const chip = read("components/sprint/AuditChip.tsx");
  assert.match(chip, /not from its description/);
  assert.doesNotMatch(chip + read("lib/sprint-audit.ts"), /\bETA\b|estimat/i);
});
