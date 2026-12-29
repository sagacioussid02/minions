process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #293: the card's state line comes from the Decision + its PR, and a
// resolved proposal never shows its stale "approval required" section.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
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
    require: (name) => (name in imports ? imports[name] : stub),
  });
  return mod;
}

const { decisionStatusLine, stripApprovalSection } = load("lib/sprint-status.ts", { "./time-format": load("lib/time-format.ts") });

const RESOLVED = "2026-12-09T18:00:00.000Z"; // Dec 9 in every US timezone
function card(overrides = {}) {
  return {
    decision_status: "pending",
    resolved_at: null,
    pr_state: null,
    pr_number: null,
    ...overrides,
  };
}

test("a pending proposal says it is waiting, with no date invented", () => {
  assert.equal(decisionStatusLine(card()), "Waiting for your approval");
});

test("an approved proposal names the day the owner approved it", () => {
  assert.equal(
    decisionStatusLine(card({ decision_status: "approved", resolved_at: RESOLVED })),
    "Approved by you on Dec 9",
  );
});

test("an executed sprint with a merged PR says both, from the two sources", () => {
  assert.equal(
    decisionStatusLine(
      card({ decision_status: "executed", resolved_at: RESOLVED, pr_state: "merged", pr_number: 7 }),
    ),
    "Approved by you on Dec 9 · PR #7 merged",
  );
});

test("an executed sprint with an open PR says the PR is opened, not merged", () => {
  assert.equal(
    decisionStatusLine(
      card({ decision_status: "executed", resolved_at: RESOLVED, pr_state: "open", pr_number: 6 }),
    ),
    "Approved by you on Dec 9 · PR #6 opened",
  );
});

test("a rejected proposal says so, with its day", () => {
  assert.equal(
    decisionStatusLine(card({ decision_status: "rejected", resolved_at: RESOLVED })),
    "Rejected by you on Dec 9",
  );
});

const BODY = [
  "## Plan",
  "",
  "Add a CI workflow and a hello.py entry point.",
  "",
  "⚠️ This sprint proposal requires operator approval before any execution begins. Please confirm approval to proceed, or request modifications.",
].join("\n");

test("while pending, the proposal body renders exactly as written", () => {
  assert.equal(stripApprovalSection(BODY, "pending"), BODY);
});

test("once approved, the approval plea is gone and the plan remains", () => {
  const out = stripApprovalSection(BODY, "approved");
  assert.ok(out.includes("Add a CI workflow"));
  assert.ok(!/requires operator approval/i.test(out));
  assert.ok(!/confirm approval/i.test(out));
});

test("once executed, the plea is gone too", () => {
  assert.ok(!/approval/i.test(stripApprovalSection(BODY, "executed") ?? ""));
});

test("a body that is only the plea becomes null, so no empty block renders", () => {
  const pleaOnly =
    "⚠️ This sprint proposal requires operator approval before any execution begins.";
  assert.equal(stripApprovalSection(pleaOnly, "executed"), null);
});

test("unrelated bodies pass through untouched at any status", () => {
  const plain = "Just a plan.\n\nTwo paragraphs, no plea.";
  assert.equal(stripApprovalSection(plain, "rejected"), plain);
  assert.equal(stripApprovalSection(null, "executed"), null);
});
