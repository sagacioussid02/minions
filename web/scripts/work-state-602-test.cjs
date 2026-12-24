/* eslint-disable @typescript-eslint/no-require-imports */
// Review of #602, finding 4: Ask's live work state ran its counts after a
// LIMIT (a 45-task sprint read as 20 tasks) and could list one PR twice.
// These run loadWorkState's own SQL in PGlite.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const TID = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod, Date, Number, Object, Math, process: { env: {} }, console,
    require: (name) => (name in imports ? imports[name] : stub),
  });
  return mod;
}

function tagged(db) {
  return async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += `$${i}` + strings[i];
    return (await db.query(text, vals)).rows;
  };
}

async function withDb(t, fn) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE engineer_runs (tenant_id uuid, decision_id text, project text, pr_url text,
      pr_state text, completed_at timestamptz, payload jsonb);
    CREATE TABLE tasks (tenant_id uuid, project text, sprint_number int, title text,
      status text, created_at timestamptz);
  `);
  try {
    await fn(db);
  } finally {
    await db.close();
  }
}

function repo(db, tid = TID) {
  return load("lib/agent-chat/repo.ts", {
    "../db": { sql: () => tagged(db) },
    "../tenant": { getTenantId: async () => tid },
  });
}

test("task totals count every task of the newest sprint, not the sample", async (t) => {
  await withDb(t, async (db) => {
    for (let i = 0; i < 45; i++) {
      await db.query("INSERT INTO tasks VALUES ($1, 'demo', 3, $2, $3, now() + ($4 || ' seconds')::interval)", [
        TID, `task ${i}`, i < 30 ? "queued" : "done", String(i),
      ]);
    }
    await db.query("INSERT INTO tasks VALUES ($1, 'demo', 2, 'old', 'queued', now())", [TID]);
    await db.query("INSERT INTO tasks VALUES ($1, 'demo', 9, 'other tenant', 'queued', now())", [OTHER]);
    const ws = await repo(db).loadWorkState("demo");
    assert.equal(ws.available, true);
    assert.equal(ws.sprintNumber, 3);
    assert.equal(ws.taskTotal, 45);
    assert.equal(ws.tasksByStatus.queued, 30);
    assert.equal(ws.tasksByStatus.done, 15);
    assert.equal(ws.openTaskCount, 30);
    assert.equal(ws.openTasks.length, 20, "the sample is capped");
    assert.ok(ws.openTasks.every((x) => x.status === "queued"), "the sample lists open tasks only");
  });
});

test("each open PR is listed once, repair rows excluded, with the full count", async (t) => {
  await withDb(t, async (db) => {
    const run = (dec, url, at, payload) =>
      db.query("INSERT INTO engineer_runs VALUES ($1, $2, 'demo', $3, 'open', $4, $5)", [TID, dec, url, at, JSON.stringify(payload)]);
    await run("d1", "https://x/pull/5", "2026-12-23T10:00:00Z", { pr_number: 5, ci_conclusion: "failure" });
    await run("d1b", "https://x/pull/5", "2026-12-23T11:00:00Z", { pr_number: 5, ci_conclusion: "success" });
    await run("fix", "https://x/pull/5", "2026-12-23T11:30:00Z", { pr_number: 5, repair_of_decision_id: "d1" });
    for (let n = 6; n <= 11; n++) await run(`d${n}`, `https://x/pull/${n}`, `2026-12-22T0${n - 6}:00:00Z`, { pr_number: n });
    await db.query("INSERT INTO engineer_runs VALUES ($1, 'o', 'demo', 'https://y/pull/1', 'open', now(), '{}')", [OTHER]);
    const ws = await repo(db).loadWorkState("demo");
    assert.equal(ws.openPrCount, 7);
    assert.equal(ws.openPrs.length, 5);
    const numbers = ws.openPrs.map((p) => p.number);
    assert.equal(new Set(numbers).size, numbers.length, "no PR listed twice");
    assert.equal(numbers[0], 5);
    assert.equal(ws.openPrs[0].ci, "success", "the newest run of the PR is the one shown");
  });
});

test("a failed read comes back as unavailable", async () => {
  const r = load("lib/agent-chat/repo.ts", {
    "../db": { sql: () => async () => { throw new Error("connection reset"); } },
    "../tenant": { getTenantId: async () => TID },
  });
  const ws = await r.loadWorkState("demo");
  assert.equal(ws.available, false);
});
