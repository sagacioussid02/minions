const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function setup({ changed = true, dispatched = true } = {}) {
  const approvals = [];
  const dispatches = [];
  const recorded = [];
  const imports = {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/mutations": {
      approveDecision: async (...args) => { approvals.push(args); return changed; },
      recordEngineerDispatch: async (...args) => { recorded.push(args); },
    },
    "@/lib/tenant": { getCurrentTenant: async () => ({ founder: false, tenant_id: "tenant-a" }) },
    "@/lib/actions-dispatch": { dispatchTenantWorkflow: async (...args) => { dispatches.push(args); return dispatched; } },
  };
  const source = fs.readFileSync(path.join(__dirname, "../app/api/decisions/[id]/approve/route.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: (name) => {
    if (!(name in imports)) throw new Error(`unexpected import: ${name}`);
    return imports[name];
  }, console });
  return { api: exports, approvals, dispatches, recorded };
}

test("approval saves the note and reports failed dispatch without losing the approval", async () => {
  const { api, approvals, dispatches, recorded } = setup({ dispatched: false });
  const result = await api.POST(
    { json: async () => ({ reason: "  Include a guide  " }) },
    { params: Promise.resolve({ id: "decision" }) },
  );
  assert.equal(result.status, 200);
  assert.equal(result.body.ok, true);
  assert.match(result.body.warning, /Approval saved.*backstop sweep will pick it up/);
  assert.deepEqual(approvals[0], ["decision", "Include a guide"]);
  assert.equal(dispatches[0][1].tenant_id, "tenant-a");
  // #197: the failure is stored on the decision, not only shown once.
  assert.deepEqual(recorded, [["decision", false]]);
});

test("a successful dispatch is recorded on the decision", async () => {
  const { api, recorded } = setup({ dispatched: true });
  const result = await api.POST(
    { json: async () => ({}) },
    { params: Promise.resolve({ id: "decision" }) },
  );
  assert.equal(result.body.warning, undefined);
  assert.deepEqual(recorded, [["decision", true]]);
});

test("invalid note is rejected before approving or dispatching", async () => {
  const { api, approvals, dispatches } = setup();
  const result = await api.POST(
    { json: async () => ({ reason: "x".repeat(4001) }) },
    { params: Promise.resolve({ id: "decision" }) },
  );
  assert.equal(result.status, 400);
  assert.equal(approvals.length, 0);
  assert.equal(dispatches.length, 0);
});
