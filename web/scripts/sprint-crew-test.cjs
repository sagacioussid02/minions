/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #294: the Sprint page's crew list — load, capacity, and the chat
// context note — derived from the cards' tasks.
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
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    console,
    require: () => stub,
  });
  return mod;
}

const {
  buildSprintCrew,
  uniqueTasks,
  sprintContextNote,
  memberAsAgent,
  effortPoints,
  MAX_OPEN_TASKS_PER_AGENT,
} = load("lib/sprint-crew.ts");

let seq = 0;
function task(overrides = {}) {
  seq += 1;
  return {
    id: `t${seq}`,
    decision_id: "d1",
    project: "hello-minions",
    sprint_number: 19,
    category: "feature",
    title: `Task ${seq}`,
    description: "",
    acceptance_criteria: "",
    owner_role: "engineer",
    owner_agent_id: "engineer@hello-minions",
    owner_display_name: "Ada Engineer",
    estimated_effort: "m",
    status: "queued",
    pr_url: null,
    pr_number: null,
    created_at: "2026-12-09T00:00:00.000Z",
    updated_at: "2026-12-09T00:00:00.000Z",
    completed_at: null,
    payload: {},
    ...overrides,
  };
}
function card(tasks) {
  return { decision_id: "d1", project: "hello-minions", tasks };
}
function agent(overrides = {}) {
  return {
    id: "engineer@hello-minions",
    display_name: "Ada Engineer",
    role: "engineer",
    role_tier: "engineering",
    project: "hello-minions",
    tier: "sonnet",
    seats: 1,
    last_event_at: null,
    last_event: null,
    last_error: null,
    last_output: null,
    last_decision_id: null,
    in_flight: false,
    errored: false,
    cost_today_usd: 0,
    status: "available",
    detail: null,
    recent_events: [],
    live_run: null,
    ...overrides,
  };
}

test("effort sizes map to Fibonacci points", () => {
  assert.equal(effortPoints("xs"), 1);
  assert.equal(effortPoints("s"), 2);
  assert.equal(effortPoints("m"), 3);
  assert.equal(effortPoints("l"), 5);
  assert.equal(effortPoints("xl"), 8);
});

test("load aggregates points taken/done and status counts per agent", () => {
  const crew = buildSprintCrew(
    [
      card([
        task({ estimated_effort: "l", status: "done" }),
        task({ estimated_effort: "s", status: "review" }),
        task({ estimated_effort: "xs", status: "blocked" }),
      ]),
    ],
    [agent()],
  );
  assert.equal(crew.members.length, 1);
  const m = crew.members[0];
  assert.equal(m.points_taken, 8);
  assert.equal(m.points_done, 5);
  assert.equal(m.done, 1);
  assert.equal(m.in_review, 1);
  assert.equal(m.blocked, 1);
  assert.equal(m.model_tier, "sonnet");
  assert.equal(m.display_name, "Ada Engineer");
});

test("capacity follows the planner's WIP cap: 3 open tasks is at capacity", () => {
  const open3 = buildSprintCrew(
    [card([task(), task(), task()])],
    [agent()],
  ).members[0];
  assert.equal(open3.open_tasks, MAX_OPEN_TASKS_PER_AGENT);
  assert.equal(open3.at_capacity, true);
  assert.equal(open3.slots_left, 0);

  const open1 = buildSprintCrew(
    [card([task(), task({ status: "done" }), task({ status: "done" })])],
    [agent()],
  ).members[0];
  assert.equal(open1.open_tasks, 1);
  assert.equal(open1.at_capacity, false);
  assert.equal(open1.slots_left, MAX_OPEN_TASKS_PER_AGENT - 1);
});

test("unassigned tasks are counted separately, cancelled ones ignored", () => {
  const crew = buildSprintCrew(
    [
      card([
        task({ owner_agent_id: null, owner_display_name: null, status: "unassigned", estimated_effort: "l" }),
        task({ status: "cancelled" }),
        task(),
      ]),
    ],
    [agent()],
  );
  assert.equal(crew.unassigned_count, 1);
  assert.equal(crew.unassigned_points, 5);
  assert.equal(crew.members.length, 1);
  assert.equal(crew.members[0].points_taken, 3);
});

test("a quiet agent (no roster row) still appears, from the task's own names", () => {
  const crew = buildSprintCrew([card([task()])], []);
  const m = crew.members[0];
  assert.equal(m.display_name, "Ada Engineer");
  assert.equal(m.role, "engineer");
  assert.equal(m.model_tier, null);
  const asAgent = memberAsAgent(m, "hello-minions");
  assert.equal(asAgent.id, "engineer@hello-minions");
  assert.equal(asAgent.display_name, "Ada Engineer");
});

test("the context note names the project, sprint, goal and the agent's own cards", () => {
  const crew = buildSprintCrew(
    [card([task({ title: "Add CI workflow", status: "blocked", estimated_effort: "m" })])],
    [agent()],
  );
  const note = sprintContextNote({
    project: "hello-minions",
    sprint_number: 19,
    goal: "Land CI at last",
    member: crew.members[0],
  });
  assert.ok(note.includes("project hello-minions, Sprint 19"));
  assert.ok(note.includes("Sprint goal: Land CI at last"));
  assert.ok(note.includes("- Add CI workflow — blocked (3 pts)"));
  assert.ok(note.length <= 2000);
});

// #764: AaaG's board read "Vera — 50 pts · 25 in review — at capacity" for
// 5 tasks of 10 points, because one decision is one card per PR it opened
// and every such card carries the decision's whole task list.
test("a decision shown as five PR cards counts each of its tasks once (#764)", () => {
  const tasks = [1, 2, 3, 4, 5].map(() =>
    task({
      project: "AaaG",
      owner_agent_id: "engineer@AaaG",
      owner_display_name: "Vera",
      estimated_effort: "s",
      status: "review",
    }),
  );
  const cards = tasks.map((_, i) => ({ ...card(tasks), pr_number: 41 + i }));
  assert.equal(uniqueTasks(cards).length, 5);
  const crew = buildSprintCrew(cards, [agent({ id: "engineer@AaaG", display_name: "Vera" })]);
  assert.equal(crew.members.length, 1);
  const vera = crew.members[0];
  assert.equal(vera.in_review, 5);
  assert.equal(vera.points_taken, 10);
  assert.equal(vera.tasks.length, 5);
});

test("tasks of different decisions are all kept (#764)", () => {
  const a = task({ decision_id: "d1" });
  const b = task({ decision_id: "d2" });
  const cards = [card([a]), { ...card([b]), decision_id: "d2" }, card([a])];
  assert.deepEqual(
    Array.from(uniqueTasks(cards), (t) => t.id),
    [a.id, b.id],
  );
});

test("an unknown model tier is not shown (#764)", () => {
  const crew = buildSprintCrew([card([task()])], [agent({ tier: "unknown" })]);
  assert.equal(crew.members[0].model_tier, null);
  const known = buildSprintCrew([card([task()])], [agent({ tier: "sonnet" })]);
  assert.equal(known.members[0].model_tier, "sonnet");
});
