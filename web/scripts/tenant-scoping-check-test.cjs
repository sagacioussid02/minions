// The tenant-scoping check reads each query on its own (GPT Sol audit
// Finding 3). The old 10-line window passed an unscoped query when any
// `tenant_id` sat nearby, missed a JOIN's second table, skipped lines that
// start with `* FROM`, and never saw `FROM ${table}`.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const CHECK = path.join(__dirname, "check-tenant-scoping.mjs");
const load = () => import(CHECK);

const gaps = async (src) => (await load()).fileGaps(src).gaps.map((g) => g.gap);

test("a query filtered on its own table passes", async () => {
  assert.deepEqual(await gaps("const a = sql`SELECT id FROM decisions WHERE tenant_id = ${t}`;"), []);
  assert.deepEqual(
    await gaps("const a = sql`SELECT d.id FROM decisions d WHERE d.tenant_id = ${t}`;"),
    [],
  );
  assert.deepEqual(
    await gaps("await sql`INSERT INTO jobs (tenant_id, kind) VALUES (${t}, ${k})`;"),
    [],
  );
});

test("a query with no tenant filter is a gap", async () => {
  assert.equal((await gaps("const b = sql`SELECT id FROM decisions WHERE project = ${p}`;")).length, 1);
});

test("an unrelated tenant_id outside the query doesn't count", async () => {
  const src = [
    "const tenant_id = session.tenantId; // unrelated",
    "const c = sql`SELECT id FROM decisions WHERE project = ${p}`;",
  ].join("\n");
  assert.equal((await gaps(src)).length, 1);
});

test("every table of a JOIN needs its own tenant predicate", async () => {
  const leaky =
    "sql`SELECT d.id FROM decisions d JOIN engineer_runs r ON r.decision_id = d.id WHERE d.tenant_id = ${t}`";
  const found = await gaps(leaky);
  assert.equal(found.length, 1);
  assert.match(found[0], /engineer_runs r/);
  const scoped =
    "sql`SELECT d.id FROM decisions d JOIN engineer_runs r ON r.decision_id = d.id AND r.tenant_id = ${t} WHERE d.tenant_id = ${t}`";
  assert.deepEqual(await gaps(scoped), []);
});

test("a SQL line that starts with `* FROM` is read, not skipped as a comment", async () => {
  const src = ["const e = sql`SELECT", "  * FROM decisions WHERE project = ${p}`;"].join("\n");
  assert.equal((await gaps(src)).length, 1);
});

test("a table name from an expression is a gap", async () => {
  const found = await gaps("pool.query(`SELECT id FROM ${table} WHERE project = $1`, [p]);");
  assert.equal(found.length, 1);
  assert.match(found[0], /expression/);
});

test("prose and SQL comments are not queries", async () => {
  assert.deepEqual(await gaps("// derive state from activity_log\nconst x = 1;"), []);
  assert.deepEqual(
    await gaps("sql`SELECT id FROM decisions WHERE tenant_id = ${t} -- unlike FROM activity_log`"),
    [],
  );
});

test("an intentional global query is marked and passes", async () => {
  const src = [
    "// tenant-scoping: allow-global — the global cap must sum every tenant.",
    "const s = sql`SELECT SUM(cost_usd) FROM cost_log`;",
  ].join("\n");
  assert.deepEqual(await gaps(src), []);
});

test("tenant tables the old list missed are now checked", async () => {
  assert.equal((await gaps("sql`SELECT * FROM tenant_projects WHERE project = ${p}`")).length, 1);
  assert.equal((await gaps("sql`UPDATE work_requests SET status = 'done' WHERE id = ${id}`")).length, 1);
});

test("the HQ source passes, and an injected gap fails the enforcing run", () => {
  const ok = spawnSync(process.execPath, [CHECK], {
    env: { ...process.env, MINIONS_ENFORCE_TENANT_SCOPING: "1" },
    encoding: "utf8",
  });
  assert.equal(ok.status, 0, ok.stdout + ok.stderr);

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "tenant-scope-"));
  fs.mkdirSync(path.join(root, "lib"));
  fs.mkdirSync(path.join(root, "app"));
  fs.writeFileSync(
    path.join(root, "lib", "q.ts"),
    "export const q = sql`SELECT d.id FROM decisions d JOIN tasks t ON t.decision_id = d.id WHERE d.tenant_id = ${t}`;\n",
  );
  const bad = spawnSync(process.execPath, [CHECK, root], {
    env: { ...process.env, MINIONS_ENFORCE_TENANT_SCOPING: "1" },
    encoding: "utf8",
  });
  assert.equal(bad.status, 1);
  assert.match(bad.stdout, /lib\/q\.ts:1 {2}JOIN tasks t/);
});
