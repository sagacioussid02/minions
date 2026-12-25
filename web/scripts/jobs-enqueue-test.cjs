/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #212, WS4: approval and onboarding enqueue durable jobs (design C6).
const assert = require("node:assert/strict");
const test = require("node:test");
const { compile, fakeDb, loadJobs } = require("./jobs-test-harness.cjs");

const TENANT = "aaaaaaaa-0000-0000-0000-000000000001";
// Objects built inside the VM belong to another realm; compare plain copies.
const plain = (v) => JSON.parse(JSON.stringify(v));

function approveRoute(opts = {}) {
  const { dispatched = true, env = {}, founder = false, failInserts = false } = opts;
  const db = opts.db ?? fakeDb({ failInserts });
  const { jobs, dispatches } = loadJobs({ dispatched, env });
  const recorded = [];
  const api = compile("app/api/decisions/[id]/approve/route.ts", {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/mutations": {
      approveDecision: async () => true,
      recordEngineerDispatch: async (...args) => { recorded.push(args); },
    },
    "@/lib/tenant": { getCurrentTenant: async () => ({ founder, tenant_id: TENANT }) },
    "@/lib/actions-dispatch": { dispatchTenantWorkflow: async (...args) => { dispatches.push(args); return dispatched; } },
    "@/lib/db": { sql: () => db },
    "@/lib/jobs": jobs,
  });
  const approve = (id = "d1") => api.POST({ json: async () => ({}) }, { params: Promise.resolve({ id }) });
  return { approve, db, dispatches, recorded };
}

function onboardRoute(opts = {}) {
  const { dispatched = true, env = {}, failInserts = false, projects = ["demo-site"], analysed = [] } = opts;
  const db = fakeDb({ failInserts });
  const realDb = db;
  const drafts = [];
  const wrapped = async (strings, ...values) => {
    const text = strings.join("?");
    if (/FROM tenant_projects/.test(text)) return projects.map((p) => ({ project: p, name: p }));
    if (/INSERT INTO dossier_drafts/.test(text)) { drafts.push(values); return []; }
    if (/SELECT DISTINCT project FROM dossier_drafts/.test(text)) return analysed.map((p) => ({ project: p }));
    return realDb(strings, ...values);
  };
  const { jobs, dispatches } = loadJobs({ dispatched, env });
  const steps = [];
  const api = compile("app/api/onboard/complete/route.ts", {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/tenant": { getCurrentTenant: async () => ({ founder: false, tenant_id: TENANT }) },
    "@/lib/onboarding": {
      saveOnboardingStep: async (...args) => { steps.push(args); },
      saveProjectAnswers: async () => {},
    },
    "@/lib/db": { sql: () => wrapped },
    "@/lib/actions-dispatch": { dispatchTenantWorkflow: async (...args) => { dispatches.push(args); return dispatched; } },
    "@/lib/jobs": jobs,
    // ten-sprint-plan task 2: these answers carry no goals (intent-overlay-test covers them).
    "@/lib/intent": {
      formIsEmpty: (f) => !(f.vision || "").trim() && !(f.targets || "").trim() && !(f.goals || []).some((g) => g.trim()),
      changeFromForm: () => ({}),
      intentProblem: () => null,
      saveIntent: async () => {
        throw new Error("no goals were given");
      },
    },
  }, { crypto: { randomUUID: () => "uuid" } });
  const purpose = opts.purpose ?? "x";
  const answers = projects.map((p) => ({ project: p, purpose, primaryUsers: "", topFeatures: "", nonGoals: "" }));
  const submit = (extra = {}) => api.POST({ json: async () => ({ answers, ...extra }) });
  return { submit, db, dispatches, steps, drafts };
}

// ---- keys ------------------------------------------------------------------------

test("dedupe keys match src/minions/jobs/models.py exactly", () => {
  // tests/test_jobs_store.py::test_dedupe_keys_are_pinned pins the same strings.
  const { jobs } = loadJobs();
  assert.equal(jobs.ritualKey(TENANT, "demo-site", "weekly_planning"), `${TENANT}:demo-site:weekly_planning`);
  assert.equal(jobs.ritualKey(TENANT, "demo-site", "scrum"), `${TENANT}:demo-site:scrum`);
  assert.equal(jobs.executeKey(TENANT, "d1"), `${TENANT}:execute_approved:d1`);
  assert.equal(jobs.siteSentryKey(TENANT, "demo-site"), `${TENANT}:demo-site:site_sentry`);
  assert.equal(jobs.siteSentryDeployKey(TENANT, "demo-site", "abc1234"), `site_sentry_deploy:${TENANT}:demo-site:abc1234`);
  assert.equal(jobs.dossierAnalysisKey(TENANT, "demo-site"), `${TENANT}:demo-site:dossier_analysis`);
  assert.equal(
    jobs.dossierAnalysisKey(TENANT, "demo-site", { onboarding: true }),
    `${TENANT}:demo-site:dossier_analysis:onboarding`,
  );
});

// ---- approve ------------------------------------------------------------------------

test("approving inserts exactly one pending execute job and wakes a worker", async () => {
  const { approve, db, dispatches } = approveRoute();
  const result = await approve();
  assert.equal(result.body.job, "queued");
  assert.equal(result.body.warning, undefined);
  assert.equal(db.jobs.length, 1);
  const [job] = db.jobs;
  assert.equal(job.kind, "execute_approved");
  assert.equal(job.tenantId, TENANT);
  assert.equal(job.project, null);
  assert.equal(job.dedupeKey, `${TENANT}:execute_approved:d1`);
  assert.deepEqual(plain(job.payload), { decision_id: "d1", source: "approval" });
  assert.deepEqual(dispatches.map((d) => d[0]), ["dispatcher.yml"]);
});

test("a double-click queues one job", async () => {
  const db = fakeDb();
  const first = approveRoute({ db });
  const second = approveRoute({ db });
  await first.approve();
  await second.approve();
  assert.equal(db.jobs.length, 1);
});

test("two approvals queue two jobs", async () => {
  const { approve, db } = approveRoute();
  await approve("d1");
  await approve("d2");
  assert.equal(db.jobs.length, 2);
});

test("a failed insert is reported loudly and nothing is woken", async () => {
  const { approve, dispatches, recorded } = approveRoute({ failInserts: true });
  const result = await approve();
  assert.equal(result.body.ok, true);
  assert.equal(result.body.job, "failed");
  assert.match(result.body.warning, /could not be queued.*safety-net sweep/);
  assert.equal(dispatches.length, 0);
  assert.deepEqual(recorded, [["d1", false]]);
});

test("a failed wake is not surfaced: the job is durable", async () => {
  const { approve, db } = approveRoute({ dispatched: false });
  const result = await approve();
  assert.equal(result.body.job, "queued");
  assert.equal(result.body.warning, undefined);
  assert.equal(db.jobs.length, 1);
});

test("the fallback flag dispatches the old workflow instead of the wake", async () => {
  const { approve, db, dispatches } = approveRoute({ env: { MINIONS_DISPATCH_VIA_ACTIONS: "1" } });
  await approve();
  assert.deepEqual(dispatches.map((d) => d[0]), ["tenant_execute_approved.yml"]);
  assert.equal(db.jobs.length, 1, "the job is queued either way");
});

test("the founder's approvals are unchanged: no job, no dispatch", async () => {
  const { approve, db, dispatches } = approveRoute({ founder: true });
  const result = await approve();
  assert.deepEqual(plain(result.body), { ok: true, id: "d1" });
  assert.equal(db.jobs.length, 0);
  assert.equal(dispatches.length, 0);
});

// ---- onboarding ------------------------------------------------------------------------

test("completing onboarding queues one analysis per project and no planning (onboarding-v2 D5)", async () => {
  const { submit, db, dispatches, steps } = onboardRoute({ projects: ["a", "b"] });
  const result = await submit();
  assert.deepEqual(plain(result.body), { ok: true, jobs: { queued: 2, failed: 0 } });
  assert.deepEqual(
    db.jobs.map((j) => [j.project, j.kind, j.dedupeKey]),
    [
      ["a", "dossier_analysis", `${TENANT}:a:dossier_analysis:onboarding`],
      ["b", "dossier_analysis", `${TENANT}:b:dossier_analysis:onboarding`],
    ],
  );
  assert.ok(db.jobs.every((j) => j.payload.source === "onboarding"));
  assert.deepEqual(dispatches.map((d) => d[0]), ["dispatcher.yml"]);
  assert.equal(steps[0][1], "complete");
});

test("submitting onboarding twice does not queue a second analysis", async () => {
  const run = onboardRoute();
  await run.submit();
  await run.submit();
  assert.equal(run.db.jobs.length, 1);
});

test("a project the crew already analysed gets no new analysis", async () => {
  const { submit, db } = onboardRoute({ projects: ["a", "b"], analysed: ["a"] });
  await submit();
  assert.deepEqual(db.jobs.map((j) => j.project), ["b"]);
});

test("the About answers are optional: nothing written means no Q&A draft", async () => {
  const blank = onboardRoute({ purpose: "  " });
  const result = await blank.submit();
  assert.equal(result.status, 200);
  assert.equal(blank.drafts.length, 0);
  assert.equal(blank.db.jobs.length, 1);
  const written = onboardRoute();
  await written.submit();
  assert.equal(written.drafts.length, 1);
});

test("a failed onboarding insert is reported", async () => {
  const { submit, dispatches } = onboardRoute({ failInserts: true });
  const result = await submit();
  assert.deepEqual(plain(result.body.jobs), { queued: 0, failed: 1 });
  assert.match(result.body.warning, /First analysis could not be queued/);
  assert.equal(dispatches.length, 0);
});

test("the fallback flag dispatches tenant_bootstrap instead of the wake", async () => {
  const { submit, db, dispatches } = onboardRoute({ env: { MINIONS_DISPATCH_VIA_ACTIONS: "1" } });
  await submit();
  assert.deepEqual(dispatches.map((d) => d[0]), ["tenant_bootstrap.yml"]);
  assert.equal(db.jobs.length, 1);
});

test("adding a project queues its one analysis and leaves onboarding's progress alone", async () => {
  const run = onboardRoute({ projects: ["old", "new"] });
  // The add flow sends answers for the new project only.
  const api = run.submit;
  const result = await api({ flow: "add_project", answers: [{ project: "new", purpose: "", primaryUsers: "", topFeatures: "", nonGoals: "" }] });
  assert.equal(result.status, 200);
  assert.deepEqual(run.db.jobs.map((j) => [j.project, j.payload.source]), [["new", "add_project"]]);
  assert.equal(run.steps.length, 0);
});
