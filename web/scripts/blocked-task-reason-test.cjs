/* eslint-disable @typescript-eslint/no-require-imports */
// Blocked renders as blocked, with the recorded reason
// (crew-ships-end-to-end task 2 / D5): the sprint surface reads the
// reason from the task's own record — payload.blocked_reason for a task
// the engineer blocked, payload.last_dispatch_skip for a pre-run
// dispatch skip stamped by execute_approved (task 1).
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
  vm.runInNewContext(compiled, { exports: mod, Date, Number, Math, Array, require });
  return mod;
}

const tb = load("lib/task-blocked.ts");
const task = (over = {}) => ({ status: "blocked", payload: {}, ...over });

test("a task the engineer blocked shows its recorded blocked_reason", () => {
  const t = task({ payload: { blocked_reason: "claim check failed twice; no PR opened" } });
  assert.equal(tb.blockedTaskReason(t), "claim check failed twice; no PR opened");
  assert.equal(tb.blockedTaskCode(t), null);
});

test("a pre-run dispatch skip shows its stamp reason and code", () => {
  const t = task({
    payload: {
      last_dispatch_skip: {
        code: "tasks_not_queued",
        reason: "Wire the export: blocked — no allowed changes; Write docs: in_progress",
        at: "2026-12-21T09:00:00Z",
      },
    },
  });
  assert.match(tb.blockedTaskReason(t), /Wire the export: blocked/);
  assert.equal(tb.blockedTaskCode(t), "tasks_not_queued");
});

test("the task's own blocked_reason wins over the dispatch stamp", () => {
  const t = task({
    payload: {
      blocked_reason: "preflight failed on step 'typecheck'",
      last_dispatch_skip: { code: "tasks_not_queued", reason: "decision-level detail", at: null },
    },
  });
  assert.equal(tb.blockedTaskReason(t), "preflight failed on step 'typecheck'");
  assert.equal(tb.blockedTaskCode(t), "tasks_not_queued");
});

test("a blocked task with no recorded reason says so (null, not invented)", () => {
  assert.equal(tb.blockedTaskReason(task()), null);
  assert.equal(tb.blockedTaskCode(task()), null);
  assert.equal(tb.blockedTaskSince(task()), null);
});

test("non-blocked tasks never surface a reason", () => {
  const t = task({ status: "in_progress", payload: { blocked_reason: "stale stamp" } });
  assert.equal(tb.blockedTaskReason(t), null);
  assert.equal(tb.blockedTaskCode(t), null);
});

test("blocked_since is read from the payload stamp", () => {
  const t = task({ payload: { blocked_reason: "x", blocked_since: "2026-12-20T00:00:00Z" } });
  assert.equal(tb.blockedTaskSince(t), "2026-12-20T00:00:00Z");
});

test("malformed stamps are ignored, not crashed on", () => {
  const t = task({ payload: { last_dispatch_skip: "nope", blocked_reason: 42 } });
  assert.equal(tb.blockedTaskReason(t), null);
  assert.equal(tb.taskDispatchSkip(t), null);
});
