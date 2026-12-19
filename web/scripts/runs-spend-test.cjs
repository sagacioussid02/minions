/* eslint-disable @typescript-eslint/no-require-imports */
// run-records D5: spend has one source (lib/runs.ts). The per-run lines plus
// the Unattributed line always reconcile to the project total, and no page
// may read cost_log anywhere else.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");

function loadRuns(query) {
  const source = fs.readFileSync(path.join(WEB, "lib/runs.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Number,
    Map,
    Set,
    require: (name) => (name === "./db" ? { sql: () => query } : require(name)),
  });
  return mod;
}

const ROWS = [
  { run_id: "r-1", title: "Sprint task: Add pricing page", kind: "sprint_task", state: "succeeded", cost_usd: 0.42 },
  { run_id: "r-2", title: "Plan sprint 4", kind: "plan", state: "succeeded", cost_usd: "0.11" },
  { run_id: null, title: null, kind: null, state: null, cost_usd: 0.07 },
];

test("per-run spend plus Unattributed equals the project total", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return ROWS;
  });
  const spend = await runs.projectSpend("tenant-a", "demo-site");
  const perRun = spend.runs.reduce((a, r) => a + r.cost_usd, 0);
  assert.ok(Math.abs(perRun + spend.unattributed_usd - spend.total_usd) < 1e-9);
  assert.ok(Math.abs(spend.total_usd - 0.6) < 1e-9);
  assert.ok(Math.abs(spend.unattributed_usd - 0.07) < 1e-9);
  assert.deepEqual([...spend.runs.map((r) => r.run_id)], ["r-1", "r-2"]);
  assert.match(calls[0].text, /GROUP BY c\.run_id/);
  assert.deepEqual([...calls[0].values.slice(-2)], ["tenant-a", "demo-site"]);
});

test("a project with no spend reads zero, not a guess", async () => {
  const runs = loadRuns(async () => []);
  const spend = await runs.projectSpend("tenant-a", "demo-site");
  assert.equal(spend.total_usd, 0);
  assert.equal(spend.unattributed_usd, 0);
  assert.equal(spend.runs.length, 0);
});

test("every spend query in runs.ts is scoped to the tenant, except the global chat cap", () => {
  const source = fs.readFileSync(path.join(WEB, "lib/runs.ts"), "utf8");
  const queries = source.split("await s`").slice(1).map((q) => q.slice(0, q.indexOf("`")));
  assert.ok(queries.length >= 7);
  for (const q of queries) {
    if (/surface' = 'agent_chat'/.test(q) && !/tenant_id/.test(q)) continue; // the global cap
    assert.match(q, /tenant_id = \$\{tid\}/, q.slice(0, 80));
  }
});

// Files allowed to read cost_log directly, and why.
const ALLOWED = {
  "lib/runs.ts": "the single source of spend",
  "lib/queries-asof.ts": "replay rebuilds a past moment from raw rows",
};
// Reads that use cost_log only to learn which projects or roles exist. Each
// carries this marker on its line; they never sum money.
const PRESENCE_MARK = "-- presence, not spend";

function walk(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (["node_modules", ".next", "scripts", "public"].includes(entry.name)) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out);
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full);
  }
  return out;
}

test("no page reads cost_log outside lib/runs.ts (tripwire)", () => {
  const offenders = [];
  for (const file of walk(WEB)) {
    const rel = path.relative(WEB, file).split(path.sep).join("/");
    if (rel in ALLOWED) continue;
    const lines = fs.readFileSync(file, "utf8").split("\n");
    lines.forEach((line, i) => {
      if (/\b(FROM|JOIN)\s+cost_log\b/i.test(line) && !line.includes(PRESENCE_MARK)) {
        offenders.push(`${rel}:${i + 1}: ${line.trim()}`);
      }
    });
  }
  assert.deepEqual(offenders, [], "read spend through lib/runs.ts instead:\n" + offenders.join("\n"));
});

test("a presence read never sums money", () => {
  for (const file of walk(WEB)) {
    for (const line of fs.readFileSync(file, "utf8").split("\n")) {
      if (line.includes(PRESENCE_MARK)) assert.doesNotMatch(line, /SUM\s*\(/i, line);
    }
  }
});
