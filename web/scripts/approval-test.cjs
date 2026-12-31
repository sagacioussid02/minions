/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const test = require("node:test");
const { compile, fakeDb, loadJobs } = require("./jobs-test-harness.cjs");

function setup({ changed = true, dispatched = true, env = {}, founder = false, failInserts = false } = {}) {
  const approvals = [];
  const recorded = [];
  const db = fakeDb({ failInserts });
  const { jobs, dispatches } = loadJobs({ dispatched, env });
  const api = compile("app/api/decisions/[id]/approve/route.ts", {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/mutations": {
      approveDecision: async (...args) => { approvals.push(args); return changed; },
      recordEngineerDispatch: async (...args) => { recorded.push(args); },
    },
    "@/lib/tenant": { getCurrentTenant: async () => ({ founder, tenant_id: "tenant-a" }) },
    "@/lib/actions-dispatch": { dispatchTenantWorkflow: async (...args) => { dispatches.push(args); return dispatched; } },
    "@/lib/db": { sql: () => db },
    "@/lib/jobs": jobs,
  });
  return { api, approvals, dispatches, recorded, db };
}

const post = (api, body = {}) =>
  api.POST({ json: async () => body }, { params: Promise.resolve({ id: "decision" }) });

test("approval saves the note and queues the engineer run", async () => {
  const { api, approvals, recorded, db } = setup();
  const result = await post(api, { reason: "  Include a guide  " });
  assert.equal(result.status, 200);
  assert.equal(result.body.ok, true);
  assert.equal(result.body.job, "queued");
  assert.deepEqual(approvals[0], ["decision", "Include a guide"]);
  assert.equal(db.jobs.length, 1);
  // #197: the state is stored on the decision, not only shown once.
  assert.deepEqual(recorded, [["decision", true]]);
});

test("with the fallback flag, a failed dispatch is reported with the backstop", async () => {
  const { api, dispatches, recorded } = setup({ dispatched: false, env: { MINIONS_DISPATCH_VIA_ACTIONS: "1" } });
  const result = await post(api);
  assert.match(result.body.warning, /Approval saved.*backstop sweep will pick it up/);
  assert.equal(dispatches[0][0], "tenant_execute_approved.yml");
  assert.equal(dispatches[0][1].tenant_id, "tenant-a");
  // The job was still queued, so the run is not lost.
  assert.deepEqual(recorded, [["decision", true]]);
});

test("invalid note is rejected before approving or queueing", async () => {
  const { api, approvals, dispatches, db } = setup();
  const result = await post(api, { reason: "x".repeat(4001) });
  assert.equal(result.status, 400);
  assert.equal(approvals.length, 0);
  assert.equal(dispatches.length, 0);
  assert.equal(db.jobs.length, 0);
});
