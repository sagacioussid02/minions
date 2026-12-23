/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const exports = {};
  vm.runInNewContext(code, { exports, console: { error() {} }, crypto: globalThis.crypto, JSON, require: (name) => imports?.[name] });
  return exports;
}
const recovery = load("lib/onboarding-recovery.ts");
test("reports a queued or running dossier only from a real job", () => {
  assert.match(recovery.setupStatus(null, false), /not yet queued/);
  assert.equal(recovery.setupStatus("pending", false), "First analysis is queued");
  assert.equal(recovery.setupStatus("running", false), "First analysis is running");
  assert.match(recovery.setupStatus("dead", false), /without a dossier/);
  assert.match(recovery.setupStatus("succeeded", true), /recorded/);
});

test("HQ refresh shows goal failure separately from recovered queue status", async () => {
  const rows = [
    { slug: "a", name: "A", status: null, generated: false, goals: { vision: "draft" } },
    { slug: "b", name: "B", status: "pending", generated: false, goals: null },
  ];
  const db = async (_, ...params) => {
    assert.deepEqual(params, ["tenant", "tenant", "tenant"]);
    return rows;
  };
  const first = await recovery.loadOnboardingRecovery(db, "tenant");
  assert.equal(first[0].unsavedGoals, "draft");
  assert.match(first[0].analysis, /not yet queued/);
  assert.equal(first[1].unsavedGoals, null);
  rows[0].status = "pending";
  rows[0].goals = null;
  const refreshed = await recovery.loadOnboardingRecovery(db, "tenant");
  assert.equal(refreshed[0].analysis, "First analysis is queued");
  assert.equal(refreshed[0].unsavedGoals, null);
});

function completion({ rejected, enqueueUnavailable, checkpointUnavailable }) {
  const markers = {};
  const enqueue = [];
  let done = false;
  const db = async (strings) => strings.join("").includes("FROM tenant_projects")
    ? [{ project: "a", name: "A" }, { project: "b", name: "B" }] : [];
  const route = load("app/api/onboard/complete/route.ts", {
    "next/server": { NextResponse: { json: (result) => result } },
    "@/lib/tenant": { getCurrentTenant: async () => ({ tenant_id: "tid" }) },
    "@/lib/onboarding": {
      saveOnboardingStep: async (_, step) => { done = step === "complete"; },
      saveProjectAnswers: async (_, project, step, data) => {
        if (project === checkpointUnavailable && step !== "about") throw new Error("checkpoint unavailable");
        if (step === "goal_recovery") markers[project] = data;
      },
    },
    "@/lib/db": { sql: () => db },
    "@/lib/actions-dispatch": {},
    "@/lib/jobs": {
      dispatchViaActions: () => false, wakeWorker: async () => true, dossierAnalysisKey: (_, project) => project,
      enqueueJob: async (_, { project }) => { enqueue.push(project); if (project === enqueueUnavailable) throw new Error("unavailable"); },
    },
    "@/lib/intent": {
      changeFromForm: () => ({}), formIsEmpty: (form) => !form.vision, intentProblem: () => null,
      saveIntent: async (_, __, name) => ({ ok: name !== rejected }),
    },
  });
  return {
    submit: () => route.POST({ json: async () => ({ answers: [{ project: "a", vision: "A" }, { project: "b", vision: "B" }] }) }),
    enqueue, markers, completed: () => done,
  };
}
test("completion persists both projects and queues both", async () => {
  const flow = completion({});
  const result = await flow.submit();
  assert.equal(result.jobs.queued, 2);
  assert.equal(flow.completed(), true);
  assert.equal(flow.markers.a.goalsNotSaved, false);
  assert.equal(flow.markers.b.goalsNotSaved, false);
});
test("declined goals and a failed enqueue do not block the other project", async () => {
  const flow = completion({ rejected: "A", enqueueUnavailable: "a" });
  const result = await flow.submit();
  assert.equal(result.jobs.queued, 1);
  assert.equal(result.jobs.failed, 1);
  assert.equal(result.goals_not_saved[0], "A");
  assert.equal(flow.completed(), true);
  assert.equal(flow.markers.a.goalsNotSaved, true);
  assert.equal(flow.markers.b.goalsNotSaved, false);
  assert.deepEqual(flow.enqueue, ["a", "b"]);
});

test("goal and completion checkpoint errors return a recoverable 200 and still queue both projects", async () => {
  const flow = completion({ rejected: "A", checkpointUnavailable: "a" });
  const result = await flow.submit();
  assert.equal(result.ok, true);
  assert.equal(result.goals_not_saved[0], "A");
  assert.equal(result.setup_status_not_saved.join(","), "A");
  assert.equal(flow.completed(), true);
  assert.deepEqual(flow.enqueue, ["a", "b"]);
});

test("manual save cleanup removes the entire draft only for the captured revision", async () => {
  const calls = [];
  const onboarding = load("lib/onboarding.ts", { "./db": { sql: () => async (strings, ...values) => {
    calls.push({ sql: strings.join("?"), values });
    return [{ step: "complete", payload: { projects: { a: { goal_recovery: { revision: "old" } } } } }];
  } } });
  const revision = await onboarding.onboardingGoalWarningRevision("tenant", "a");
  await onboarding.clearOnboardingGoalWarning("tenant", "a", revision);
  assert.equal(revision, "old");
  assert.match(calls[1].sql, /payload #- ARRAY\[/);
  assert.match(calls[1].sql, /->>'revision' = \?/);
  assert.deepEqual(calls[1].values, ["a", "tenant", "a", "old"]);
  assert.match(recovery.setupStatus(null, false, true), /operator/);
});
