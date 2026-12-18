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
  const { dispatched = true, env = {}, failInserts = false, projects = ["demo-site"] } = opts;
  const db = fakeDb({ failInserts });
  const realDb = db;
  const wrapped = async (strings, ...values) => {
    const text = strings.join("?");
    if (/FROM tenant_projects/.test(text)) return projects.map((p) => ({ project: p, name: p }));
    if (/INSERT INTO dossier_drafts/.test(text)) return [];
    return realDb(strings, ...values);
  };
  const { jobs, dispatches } = loadJobs({ dispatched, env });
  const steps = [];
  const api = compile("app/api/onboard/dossier/route.ts", {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/tenant": { getCurrentTenant: async () => ({ founder: false, tenant_id: TENANT }) },
    "@/lib/onboarding": {
      saveOnboardingStep: async (...args) => { steps.push(args); },
      saveProjectAnswers: async () => {},
    },
    "@/lib/db": { sql: () => wrapped },
    "@/lib/actions-dispatch": { dispatchTenantWorkflow: async (...args) => { dispatches.push(args); return dispatched; } },
    "@/lib/jobs": jobs,
  }, { crypto: { randomUUID: () => "uuid" } });
  const answers = projects.map((p) => ({ project: p, purpose: "x", primaryUsers: "", topFeatures: "", nonGoals: "" }));
  const submit = () => api.POST({ json: async () => ({ answers }) });
  return { submit, db, dispatches, steps };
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

test("onboarding queues planning and scrum for every project and wakes a worker", async () => {
  const { submit, db, dispatches, steps } = onboardRoute({ projects: ["a", "b"] });
  const result = await submit();
  assert.deepEqual(plain(result.body), { ok: true, jobs: { queued: 4, failed: 0 } });
  assert.deepEqual(
    db.jobs.map((j) => [j.project, j.kind, j.dedupeKey]),
    [
      ["a", "weekly_planning", `${TENANT}:a:weekly_planning`],
      ["a", "scrum", `${TENANT}:a:scrum`],
      ["b", "weekly_planning", `${TENANT}:b:weekly_planning`],
      ["b", "scrum", `${TENANT}:b:scrum`],
    ],
  );
  assert.ok(db.jobs.every((j) => j.payload.source === "onboarding"));
  assert.deepEqual(dispatches.map((d) => d[0]), ["dispatcher.yml"]);
  assert.equal(steps[0][1], "complete");
});

test("submitting onboarding twice does not queue a second first sprint", async () => {
  const run = onboardRoute();
  await run.submit();
  await run.submit();
  assert.equal(run.db.jobs.length, 2);
});

test("a failed onboarding insert is reported", async () => {
  const { submit, dispatches } = onboardRoute({ failInserts: true });
  const result = await submit();
  assert.deepEqual(plain(result.body.jobs), { queued: 0, failed: 2 });
  assert.match(result.body.warning, /could not be fully queued/);
  assert.equal(dispatches.length, 0);
});

test("the fallback flag dispatches tenant_bootstrap instead of the wake", async () => {
  const { submit, db, dispatches } = onboardRoute({ env: { MINIONS_DISPATCH_VIA_ACTIONS: "1" } });
  await submit();
  assert.deepEqual(dispatches.map((d) => d[0]), ["tenant_bootstrap.yml"]);
  assert.equal(db.jobs.length, 2);
});
