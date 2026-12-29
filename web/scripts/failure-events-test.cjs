/* eslint-disable @typescript-eslint/no-require-imports */
// First-user test M3/B1: one definition of a failure for every HQ surface.
// On Dec 23 Home said "No new failures" beside River rows reading "Failed",
// and an "Ask your crew" error was counted nowhere.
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
  vm.runInNewContext(compiled, { exports: mod });
  return mod;
}

const fe = load("lib/failure-events.ts");

test("what Home counted and what the River called Failed are now the same set", () => {
  for (const event of ["crew_failed", "llm_fallback", "site_down", "deploy_check_failed", "ask_failed"]) {
    assert.equal(fe.isFailureEvent({ event }), true, event);
  }
  assert.equal(fe.isFailureEvent({ event: "job_dead" }), true);
  assert.equal(fe.isFailureEvent({ event: "job_dead", recovered_at: "2026-12-23T05:00:00Z" }), false);
  assert.equal(fe.isFailureEvent({ event: "pr_opened" }), false);
});

test("an operator's config notice is not a tenant's failure", () => {
  assert.equal(fe.isFailureEvent({ event: "llm_fallback_unconfigured" }), false);
  assert.ok(!fe.FAILURE_EVENT_KINDS.includes("llm_fallback_unconfigured"));
});

test("Home, the River and Needs-you all read the shared definition", () => {
  assert.match(read("lib/lively-home.ts"), /isFailureEvent\(e\)/);
  assert.doesNotMatch(read("lib/lively-home.ts"), /const FAILURE_SET/);
  assert.match(read("lib/activity-renderer.ts"), /isFailureEvent\(e\) \? "failure" : null/);
  assert.match(read("lib/needs-you.ts"), /FAILURE_EVENTS = FAILURE_EVENT_KINDS/);
});

test("an Ask your crew error is recorded as ask_failed", () => {
  const route = read("app/api/agents/[agent_id]/chat/route.ts");
  assert.match(route, /'ask_failed'/);
  assert.match(route, /tenant\.tenant_id/);
});
