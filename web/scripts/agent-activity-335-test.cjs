/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #335: the agent activity profile says what the agent did, not the
// event name. Rows below mirror real activity_log payload shapes.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

function load(file) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, require });
  return mod;
}

const act = load("lib/agent-activity.ts");

const row = (event, payload = {}, extra = {}) => ({
  ts: extra.ts ?? "2026-12-09T14:08:15Z",
  event,
  decision_id: extra.decision_id ?? null,
  decision_summary: extra.decision_summary ?? null,
  error: extra.error ?? null,
  payload: { event, ...payload },
});

const SCRUM = row(
  "scrum_created",
  {
    crew: "scrum",
    summary:
      "demo-app scrum: 0 recent Decision(s), 1 open PR(s), 0 merged PR(s), 15 open question(s). Blockers: 3. Next: Product Owner or PM should answer open questions before planning more work",
    blocker_count: 3,
    open_pr_count: 1,
    decisions_count: 0,
  },
  { decision_id: "d-scrum", decision_summary: "demo-app scrum: 0 recent Decision(s)…" },
);

const SPOKE = row("agent_spoke", {
  crew: "discoverer",
  preview:
    "# Hot spots\n\n## 1. JWT Middleware Absent on All Protected Routes\nThe Go API registers order routes with a TODO (`api/main.go:30`):\n\n```go\n// TODO: Add JWT middleware\n",
});

test("a scrum says its counts and the next step", () => {
  const { sentence, detail } = act.describeAgentEvent(SCRUM);
  // #393: the fixture's summary is the legacy format ("15 open question(s)")
  // — a crew-wide live total with no slice label. It is never shown to the
  // operator as questions waiting on them, so no question count appears.
  assert.equal(sentence, "Ran the scrum · 1 open PR, 3 blockers");
  assert.equal(detail, "Product Owner or PM should answer open questions before planning more work");
});

test("a scrum's structured payload counts say what is waiting on you (#393)", () => {
  const { sentence } = act.describeAgentEvent(
    row("scrum_created", {
      crew: "scrum",
      summary:
        "demo-app scrum: 0 recent Decision(s), 1 open PR(s), 0 merged PR(s), 2 question(s) waiting on the operator; 18 live across the crew. Blockers: 3. Next: plan",
      blocker_count: 3,
      open_pr_count: 1,
      decisions_count: 0,
      questions_waiting_count: 2,
      questions_live_count: 18,
    }),
  );
  assert.equal(sentence, "Ran the scrum · 1 open PR, 2 questions waiting on you, 3 blockers");
});

test("the labelled prose alone carries the waiting count (#393)", () => {
  const { sentence } = act.describeAgentEvent(
    row("scrum_created", {
      crew: "scrum",
      summary:
        "demo-app scrum: 0 recent Decision(s), 0 open PR(s), 0 merged PR(s), 1 question(s) waiting on the operator; 18 live across the crew. Blockers: 0. Next: plan",
    }),
  );
  assert.equal(sentence, "Ran the scrum · 1 question waiting on you");
});

test("zero waiting shows no question count, however many are live (#393)", () => {
  const { sentence } = act.describeAgentEvent(
    row("scrum_created", {
      crew: "scrum",
      summary:
        "demo-app scrum: 0 recent Decision(s), 0 open PR(s), 0 merged PR(s), 0 question(s) waiting on the operator; 18 live across the crew. Blockers: 0. Next: plan",
      questions_waiting_count: 0,
      questions_live_count: 18,
    }),
  );
  assert.equal(sentence, "Ran the scrum · nothing in flight");
});

test("an empty scrum says nothing is in flight", () => {
  const { sentence } = act.describeAgentEvent(
    row("scrum_created", { summary: "x scrum: 0 recent Decision(s). Next: plan", blocker_count: 0 }),
  );
  assert.equal(sentence, "Ran the scrum · nothing in flight");
});

test("what an agent wrote becomes its topic and its first point", () => {
  const { sentence, detail } = act.describeAgentEvent(SPOKE);
  assert.equal(sentence, "Discovery · Hot spots");
  assert.equal(detail, "JWT Middleware Absent on All Protected Routes");
});

test("a plain sentence from an agent is the detail, under its crew", () => {
  const { sentence, detail } = act.describeAgentEvent(
    row("agent_spoke", { crew: "scrum", preview: "No open PRs in flight right now." }),
  );
  assert.equal(sentence, "Scrum · shared notes");
  assert.equal(detail, "No open PRs in flight right now.");
});

test("crew runs name the crew and the decision; failures carry the error", () => {
  const done = act.describeAgentEvent(
    row("crew_finished", { crew: "engineer" }, { decision_summary: "Add a health endpoint" }),
  );
  assert.equal(done.sentence, 'Finished Engineering · "Add a health endpoint"');
  const failed = act.describeAgentEvent(
    row("crew_failed", { crew: "qa_engineer" }, { error: "credit balance is too low" }),
  );
  assert.equal(failed.sentence, "QA failed");
  assert.equal(failed.detail, "credit balance is too low");
  const long = "x".repeat(400);
  const whole = act.describeAgentEvent(row("crew_failed", { crew: "engineer" }, { error: long }));
  assert.equal(whole.detail, long, "a failed run's error is never cut");
});

test("questions and incidents say what they were about", () => {
  const q = act.describeAgentEvent(
    row("question_withdrawn", { reason: "PR merged", question: "Reviewers still request changes on PR 78." }),
  );
  assert.equal(q.sentence, "Withdrew a question · PR merged");
  assert.equal(q.detail, "Reviewers still request changes on PR 78.");
  const inc = act.describeAgentEvent(
    row("incident_resolved", { severity: "high", detail: "all LLM providers exhausted" }),
  );
  assert.equal(inc.sentence, "Incident resolved · high");
  assert.equal(inc.detail, "all LLM providers exhausted");
});

test("no event renders as a bare enum or 'agent spoke'", () => {
  const events = [
    "crew_checkin", "scrum_created", "agent_spoke", "crew_started", "crew_finished",
    "crew_failed", "decision_submitted", "decision_resolved", "sprint_planned",
    "sprint_skipped", "pr_opened", "pr_merged", "question_submitted",
    "question_withdrawn", "incident_opened", "incident_resolved",
    "audit_finding_created", "monthly_demo_ready",
  ];
  for (const e of events) {
    const { sentence } = act.describeAgentEvent(row(e, { crew: "monthly_demo" }));
    assert.doesNotMatch(sentence, /_/, `${e}: ${sentence}`);
    assert.doesNotMatch(sentence, /^agent spoke$/i, e);
    assert.ok(sentence.length <= 96, e);
  }
});

test("runs of check-ins fold into one line with the newest time", () => {
  const rows = [
    row("crew_checkin", {}, { ts: "2026-12-14T13:39:00Z" }),
    row("crew_checkin", {}, { ts: "2026-12-07T13:35:00Z" }),
    row("crew_checkin", {}, { ts: "2026-11-30T13:35:00Z" }),
    SCRUM,
    row("crew_checkin", {}, { ts: "2026-11-23T13:35:00Z" }),
  ];
  const lines = act.activityLines(rows, 8);
  assert.equal(lines.length, 3);
  assert.equal(lines[0].sentence, "Checked in ×3, available for work");
  assert.equal(lines[0].count, 3);
  assert.equal(lines[0].ts, "2026-12-14T13:39:00Z");
  assert.equal(lines[1].event, "scrum_created");
  assert.equal(lines[2].count, 1);
});

test("the line limit counts lines, not rows", () => {
  const rows = [row("crew_checkin"), row("crew_checkin"), SPOKE, SCRUM, SPOKE];
  const lines = act.activityLines(rows, 2);
  assert.equal(lines.map((l) => l.event).join(","), "crew_checkin,agent_spoke");
  assert.equal(lines[0].count, 2);
});

test("the decision chip names the work, and is skipped when the line says it", () => {
  const [scrum] = act.activityLines([SCRUM]);
  assert.equal(scrum.decision_label, null, "a scrum's own record is not work");
  const [quoted] = act.activityLines([
    row("crew_started", { crew: "engineer" }, { decision_id: "d1", decision_summary: "Add a health endpoint" }),
  ]);
  assert.equal(quoted.decision_label, null, "already quoted in the line");
  const [chip] = act.activityLines([
    row("question_withdrawn", { reason: "PR merged" }, { decision_id: "d2", decision_summary: "Persist quota beyond memory" }),
  ]);
  assert.equal(chip.decision_label, "Persist quota beyond memory");
  assert.equal(chip.decision_id, "d2");
});

test("the profile query feeds the describer and Memory reads what the agent learned", () => {
  const queries = read("lib/queries.ts");
  assert.match(queries, /activityLines\(rows, 8\)/);
  assert.doesNotMatch(queries, /checked in as available/);
  const route = read("app/api/agent-memory/[id]/route.ts");
  assert.match(route, /listLearningForAgent\(agentId, 5\)/);
  const floor = read("components/floor/Floor.tsx");
  assert.match(floor, /What this agent learned/);
  assert.match(floor, /event\.detail/);
  assert.doesNotMatch(floor, /Decision \{event\.decision_id\.slice\(0, 8\)\}/);
});
