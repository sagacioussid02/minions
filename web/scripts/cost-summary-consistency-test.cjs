/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function loadModule(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, console, process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

function loadQueries(imports) {
  const source = fs.readFileSync(path.join(__dirname, "..", "lib/queries.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    Date,
    console,
    process: { env: {} },
    require: (name) => name in imports ? imports[name] : require(name),
  });
  return exports;
}

test("HQ cost summary reads weekly and project spend from one tenant snapshot", async () => {
  const calls = [];
  const row = {
    today_usd: 0.02,
    week_to_date_usd: 0.02,
    lifetime_usd: 0.05,
    no_project_usd: 0.03, no_run_usd: 0.04, project_no_run_usd: 0.01,
    weekly_budget_usd: 25,
    sandbox_limits: [
      { project: "demo-site", limit_usd: 100, recorded_spend_usd: 0.02 },
    ],
    effective_rows: 3,
    raw_rows: 3,
    run_count: 2,
    work_evidence: 0,
    paid_evidence: 0,
    source_at: "2026-12-29T20:00:00Z",
  };
  const query = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [row];
  };
  const queries = loadQueries({
    "./incident-brief": {}, "./pr-verification": loadModule("lib/pr-verification.ts"),
    "./db": { sql: () => query },
    "./runs": loadModule("lib/runs.ts", { "./db": { sql: () => query } }),
    "./tenant": { getTenantId: async () => "tenant-a", getCurrentTenant: async () => ({}) },
    "./schemas": {},
    "./roles": { tierFor: () => "engineering" },
    "./activity-renderer": { describe: () => "", deepLinks: () => [] },
    "./error-presentation": { humanizeEventName: (n) => n },
    "./card-plan": loadModule("lib/card-plan.ts"),
    "./roster": { configuredAgentRoster: () => [] }, "./agent-activity": loadModule("lib/agent-activity.ts"), "./agent-work": loadModule("lib/agent-work.ts"),
    "./settings": { normalizeTeam: () => null },
    "./team": { rowsOnSeats: (rows) => rows, seatKey: (role, project) => `${role}@${project ?? "shared"}` },
    "./meetings/rituals": {}, "./meetings/format": {},
    "./sentry": loadModule("lib/sentry.ts"),
  });

  const summary = await queries.costSummary();

  assert.equal(calls.length, 1);
  assert.match(calls[0].text, /FROM cost_log/);
  assert.match(calls[0].text, /FROM tenant_projects/);
  // One snapshot, one tenant: every bound value is the tenant id, the
  // as-of (null = now), or one of the canonical window bounds the
  // snapshot computes once (PR 5 task 5) — never another tenant.
  assert.ok(
    calls[0].values.every(
      (value) =>
        value === "tenant-a" ||
        value === null ||
        (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value)),
    ),
  );
  assert.ok(calls[0].values.includes("tenant-a"));
  assert.equal(summary.week_to_date_usd, 0.02);
  assert.equal(summary.sandbox_limits[0].recorded_spend_usd, 0.02);
  assert.equal(summary.week_cap_usd, 25);
  // RCA-3 S1: the display aggregation partitions the lifetime total — the
  // $0.03 the one project line doesn't cover surfaces as unattributed_usd
  // (its own "Unattributed" line), so the displayed parts sum to the
  // displayed total. The #166 counts-against-the-limit semantics live in
  // the Python budget guard, not in this display join.
  assert.equal(summary.lifetime_usd, 0.05);
  // Raw signed remainder; cents are the display's policy (#784).
  assert.ok(Math.abs(summary.unattributed_usd - 0.03) < 1e-9);
  // #772: the same one statement also says what the ledger proves.
  assert.equal(summary.ledger.status, "recorded");
  assert.equal(summary.ledger.effective_rows, 3);
  assert.equal(summary.ledger.source_at, "2026-12-29T20:00:00.000Z");
  assert.match(calls[0].text, /FROM runs r/);
  assert.match(calls[0].text, /FROM budget_holds h/);
  assert.doesNotMatch(calls[0].text, /OR c\.project IS NULL/);
});
