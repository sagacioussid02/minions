/* eslint-disable @typescript-eslint/no-require-imports */
// crew-lead-loop task 1: the project page shows the latest `sprint_lead`
// record the Python sweep wrote, beside the floor line — display only.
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
  vm.runInNewContext(compiled, { exports: mod, Date, JSON, Number, Array, String, Set, Object });
  return mod;
}

const lead = load("lib/sprint-lead.ts");
const ROW = {
  payload: JSON.stringify({
    timestamp: "2026-12-25T12:00:00Z",
    event: "sprint_lead",
    run_id: "sprint-lead-d-9-0",
    crew: "sprint_lead",
    project: "demo",
    decision_id: "d-9",
    agents: ["product_owner"],
    section: "snapshot",
    sprint_number: 3,
    commitment: { target: 2, basis: "crew_ready", approver: "owner" },
    crew_ready: 1,
    merged: 1,
    waiting_on_owner: 0,
    target: 2,
    basis: "crew_ready",
    verdict: "below_floor",
    closed: true,
    decisions: [
      {
        kind: "replan",
        object: { original_task_id: "t-1", replacement_task_id: "t-2" },
        source_records: ["task:t-1", "task:t-2"],
        actor: "product_owner",
      },
    ],
    owner_touches: { total: 2, per_pr: { 7: 2 }, per_merged_pr: 2, counted: "question_records" },
    kpi_deltas: [{ kpi: "ci_pass_rate", start: 0.5, latest: 0.75 }],
    sprint_review: "open",
    learning_facts: [],
    close_assessment:
      "Sprint 3 closed below its delivery floor: 1 crew-ready of a target of 2. " +
      "The product owner owns this below-floor result.",
  }),
  ts: new Date("2026-12-25T12:00:00Z"),
};

test("a stored lead record becomes the view the UI shows", () => {
  const v = lead.toLeadView(ROW);
  assert.equal(v.decision_id, "d-9");
  assert.equal(v.commitment.approver, "owner");
  assert.equal(v.commitment.target, 2);
  assert.equal(v.decisions.length, 1);
  assert.equal(v.decisions[0].kind, "replan");
  assert.equal(v.owner_touches_total, 2);
  assert.equal(v.owner_touches_per_pr["7"], 2);
  assert.equal(v.owner_touches_per_merged_pr, 2);
  assert.match(v.close_assessment, /product owner owns this below-floor result/);
  assert.equal(
    lead.leadLine(v),
    "Lead commitment: floor of 2 crew-ready, approved by the owner.",
  );
  assert.match(lead.decisionLine(v.decisions[0]), /replan \(product_owner\): original_task_id=t-1/);
  assert.match(lead.ownerTouchesLine(v), /Owner touches: 2 asks on merged PRs \(2 per merged PR\)/);
});

test("decision-section entries and malformed records are not snapshots", () => {
  const decisionRow = {
    payload: JSON.stringify({ section: "decision", decision: { kind: "replan" } }),
    ts: new Date(),
  };
  assert.equal(lead.toLeadView(decisionRow), null);
  assert.equal(lead.toLeadView({ payload: "{not json", ts: new Date() }), null);
  assert.equal(
    lead.toLeadView({ payload: JSON.stringify({ section: "snapshot" }), ts: new Date() }),
    null,
  );
});

test("the latest-record read is tenant scoped and reads the record only", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [
      {
        payload: JSON.stringify({ section: "decision", decision: { kind: "ruling" } }),
        ts: new Date("2026-12-25T13:00:00Z"),
      },
      ROW,
    ];
  };
  const v = await lead.latestSprintLead(db, "tenant-a", "demo");
  assert.equal(v.decision_id, "d-9"); // the newer decision entry is skipped
  assert.match(calls[0].text, /FROM activity_log\s+WHERE tenant_id = \?/);
  assert.equal(calls[0].values[0], "tenant-a");
  assert.match(calls[0].text, /event = 'sprint_lead'/);
  assert.doesNotMatch(calls[0].text, /sprint_audits|engineer_runs|tasks/);
});

test("the project page renders the lead record beside the floor line", () => {
  const page = read("app/hq/projects/[slug]/page.tsx");
  assert.match(page, /latestSprintLead\(db, tenant\.tenant_id, project\.name\)/);
  assert.match(page, /<LeadLine lead=\{lead\}/);
  assert.match(page, /<FloorLine floor=\{floor\}/);
  const line = read("components/sprint/LeadLine.tsx");
  assert.match(line, /leadLine\(lead\)/);
  assert.match(line, /decisionLine\(d\)/);
  assert.match(line, /close_assessment/);
});
