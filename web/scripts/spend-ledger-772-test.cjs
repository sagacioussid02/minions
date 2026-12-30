/* eslint-disable @typescript-eslint/no-require-imports */
// #772 (HQ flip cure, Dot's plan review): one effective ledger for every
// spend read, a ledger state instead of a plausible $0.00, one snapshot
// for the spend detail page, and provenance on the cost answer itself.
// The SQL tests execute the real statements in PGlite.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");

function load(rel, imports = {}) {
  const source = fs.readFileSync(path.join(WEB, rel), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, module: { exports }, process, Number, Map, Set, Date, JSON, Math, Error, Promise, URL,
    fetch: (...a) => global.fetch(...a),
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const T = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";
const RUN = "aaaaaaaa-0000-4000-8000-000000000001";
const CHILD = "aaaaaaaa-0000-4000-8000-000000000002";
const OTHER_RUN = "aaaaaaaa-0000-4000-8000-000000000003";

async function pglite(t) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return null;
  }
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE cost_log (id bigserial, ts timestamptz, tenant_id uuid, run_id uuid, project text,
      role text, decision_id text, cost_usd float8, payload jsonb);
    CREATE TABLE runs (id uuid, tenant_id uuid, parent_id uuid, created_at timestamptz, kind text,
      title text, state text, subject jsonb);
    CREATE TABLE tenant_projects (tenant_id uuid, project text, manifest_json jsonb);
    CREATE TABLE budget_holds (id uuid, tenant_id uuid, project text, operation text, status text,
      reason text, amount_usd float8, consumed_usd float8, created_at timestamptz, closed_at timestamptz);
    CREATE TABLE engineer_runs (tenant_id uuid, decision_id text, task_key text, pr_url text,
      pr_state text, completed_at timestamptz, payload jsonb);
  `);
  const tagged = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += `$${i}` + strings[i];
    return (await db.query(text, vals.map((v) => (v instanceof Date ? v.toISOString() : v)))).rows;
  };
  return { db, tagged };
}

async function cost(db, row) {
  await db.query(
    "INSERT INTO cost_log (ts, tenant_id, run_id, project, decision_id, cost_usd, payload) VALUES ($1,$2,$3,$4,$5,$6,$7)",
    [row.ts ?? "2026-12-29T10:00:00Z", row.tenant ?? T, row.run ?? null, row.project ?? "demo",
     row.decision ?? null, row.usd, JSON.stringify(row.payload ?? {})],
  );
}

// Dot's fixture: estimate $5, final $3 replaces it (attributed to the
// child run), signed correction -$1, and a foreign tenant's $99.
async function dotFixture(db) {
  await db.query("INSERT INTO runs (id, tenant_id, parent_id, created_at) VALUES ($1,$2,NULL,'2026-12-29T09:00:00Z')", [RUN, T]);
  await db.query("INSERT INTO runs (id, tenant_id, parent_id, created_at) VALUES ($1,$2,$3,'2026-12-29T09:01:00Z')", [CHILD, T, RUN]);
  await db.query("INSERT INTO runs (id, tenant_id, parent_id, created_at) VALUES ($1,$2,NULL,'2026-12-29T09:00:00Z')", [OTHER_RUN, OTHER]);
  await cost(db, { ts: "2026-12-29T10:00:00Z", run: RUN, decision: "d-1", usd: 5,
    payload: { kind: "estimate", entry_id: "e-1" } });
  await cost(db, { ts: "2026-12-29T11:00:00Z", run: CHILD, decision: "d-1", usd: 3,
    payload: { kind: "final", supersedes: "e-1" } });
  await cost(db, { ts: "2026-12-29T12:00:00Z", run: RUN, decision: "d-1", usd: -1,
    payload: { kind: "correction" } });
  await cost(db, { ts: "2026-12-29T10:00:00Z", tenant: OTHER, run: OTHER_RUN, decision: "d-1", usd: 99 });
}

test("run, decision and tenant totals use one effective ledger (real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  await dotFixture(h.db);
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  // Before #772 the run and decision paths counted the superseded
  // estimate too ($7); now every path agrees on $2.
  assert.equal(await runs.runSpend(T, RUN), 2);
  assert.equal((await runs.spendByDecision(T, ["d-1"])).get("d-1"), 2);
  const snap = await runs.tenantSpendSnapshot(T, null);
  assert.equal(snap.lifetime_usd, 2);
  assert.equal(snap.ledger.status, "recorded");
  assert.equal(snap.ledger.effective_rows, 2); // final + correction
  assert.equal(snap.ledger.raw_rows, 3);
  // As of before the final, the estimate still counts on every path.
  const before = await runs.tenantSpendSnapshot(T, new Date("2026-12-29T10:30:00Z"));
  assert.equal(before.lifetime_usd, 5);
  assert.equal(before.ledger.source_at, "2026-12-29T10:30:00.000Z");
  await h.db.close();
});

test("a direct run line and its descendants are not double counted", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  await dotFixture(h.db);
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  assert.equal(await runs.runSpend(T, CHILD), 3); // the child's own final
  assert.equal(await runs.runSpend(T, RUN), 2); // parent: -1 own + 3 child
  await h.db.close();
});

test("the ledger state follows evidence at the cutoff, never today's counts (real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  const status = async (asOf = null) => (await runs.tenantSpendSnapshot(T, asOf)).ledger.status;
  // Fresh tenant, a project and no runs.
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\"}')", [T]);
  assert.equal(await status(), "no_activity");
  // Free-only or failed-before-provider runs: runs, nothing shows payment.
  await h.db.query("INSERT INTO runs (id, tenant_id, created_at) VALUES ($1,$2,'2026-12-29T09:00:00Z')", [RUN, T]);
  assert.equal(await status(), "unverified");
  // Before that run existed, the past view had no activity.
  assert.equal(await status(new Date("2026-12-29T08:00:00Z")), "no_activity");
  // Dot #780 r1 item 1: a PR alone is work, not billing (a dossier
  // refresh opens PRs with no provider call), so it stays unverified.
  await h.db.query("INSERT INTO engineer_runs (tenant_id, pr_url, completed_at) VALUES ($1, 'https://x/pull/1', '2026-12-29T12:00:00Z')", [T]);
  assert.equal(await status(), "unverified");
  // Confirmed billing with no ledger: a hold that consumed money.
  await h.db.query("INSERT INTO budget_holds (tenant_id, consumed_usd, status, closed_at) VALUES ($1, 0.4, 'settled', '2026-12-29T12:00:00Z')", [T]);
  assert.equal(await status(), "missing");
  assert.equal(await status(new Date("2026-12-29T10:00:00Z")), "unverified");
  // An open hold's consumption time is unknown: not evidence for a past cutoff.
  await h.db.query("INSERT INTO budget_holds (tenant_id, consumed_usd, status, closed_at) VALUES ($1, 0.2, 'open', NULL)", [T]);
  assert.equal((await runs.tenantSpendSnapshot(T, new Date("2026-12-29T11:00:00Z"))).ledger.paid_evidence, 0);
  // A zero-dollar row is recorded, not missing.
  await cost(h.db, { ts: "2026-12-29T13:00:00Z", usd: 0 });
  assert.equal(await status(), "recorded");
  // Another tenant's rows prove nothing here.
  assert.equal((await runs.tenantSpendSnapshot(OTHER, null)).ledger.status, "no_activity");
  await h.db.close();
});

test("a correction that nets to zero is recorded, and a consumed hold is evidence (real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  await h.db.query("INSERT INTO budget_holds (tenant_id, consumed_usd, status, closed_at) VALUES ($1, 0.4, 'settled', '2026-12-29T10:00:00Z')", [T]);
  assert.equal((await runs.tenantSpendSnapshot(T, null)).ledger.status, "missing");
  await cost(h.db, { usd: 0.4 });
  await cost(h.db, { usd: -0.4, payload: { kind: "correction" } });
  const snap = await runs.tenantSpendSnapshot(T, null);
  assert.equal(snap.lifetime_usd, 0);
  assert.equal(snap.ledger.status, "recorded");
  await h.db.close();
});

test("the spend detail headline and drill-down come from one read-only snapshot", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  await dotFixture(h.db);
  const opts = [];
  const lazy = (strings, ...vals) => ({ strings, vals });
  const tag = Object.assign(h.tagged, {
    transaction: async (fn, o) => {
      opts.push(o);
      const queries = fn(lazy);
      await h.db.exec("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
      const out = [];
      for (const q of queries) out.push(await h.tagged(q.strings, ...q.vals));
      await h.db.exec("COMMIT");
      return out;
    },
  });
  const runs = load("lib/runs.ts", { "./db": { sql: () => tag } });
  const { snapshot, detail } = await runs.spendDetailSnapshot(T);
  assert.deepEqual({ ...opts[0] }, { readOnly: true, isolationLevel: "RepeatableRead" });
  assert.equal(snapshot.lifetime_usd, 2);
  assert.equal(detail.total_usd, 2); // the parts sum to the headline
  await h.db.close();
});

test("a snapshot that returns no row is unreadable, never $0.00", async () => {
  const runs = load("lib/runs.ts", { "./db": { sql: () => async () => [] } });
  await assert.rejects(runs.tenantSpendSnapshot(T), /no row/);
});

test("ledgerStatus: Dot's taxonomy", () => {
  const { ledgerStatus } = load("lib/runs.ts", { "./db": { sql: () => null } });
  const c = (o) => ({ effective_rows: 0, raw_rows: 0, run_count: 0, paid_evidence: 0, ...o });
  assert.equal(ledgerStatus(c({})), "no_activity");
  assert.equal(ledgerStatus(c({ run_count: 3 })), "unverified");
  assert.equal(ledgerStatus(c({ work_evidence: 1 })), "unverified"); // PR-only work
  assert.equal(ledgerStatus(c({ run_count: 3, paid_evidence: 1 })), "missing");
  assert.equal(ledgerStatus(c({ raw_rows: 1 })), "recorded"); // only superseded rows
  assert.equal(ledgerStatus(c({ effective_rows: 2, paid_evidence: 1 })), "recorded");
});

// ---- provenance ----------------------------------------------------------------

test("the DB label uses the reader's precedence, never the writer stamp's", () => {
  const bi = load("lib/build-info.ts");
  const saved = { ...process.env };
  try {
    process.env.MINIONS_DATABASE_URL = "postgresql://u:secret@right-pooler.example.test:5432/neondb?sslmode=require";
    process.env.DATABASE_URL = "postgresql://u:secret@wrong.example.test/other";
    assert.equal(bi.servingDbEndpointLabel(), "right-pooler.example.test/neondb");
    assert.doesNotMatch(bi.servingDbEndpointLabel(), /secret|5432|sslmode|u:/);
    delete process.env.MINIONS_DATABASE_URL;
    assert.equal(bi.servingDbEndpointLabel(), "wrong.example.test/other");
    assert.equal(bi.dbEndpointLabel("not a url"), "db unknown");
    assert.equal(bi.dbEndpointLabel(undefined), "db unknown");
    // A missing deployment id on Vercel is unknown, not local.
    delete process.env.VERCEL_DEPLOYMENT_ID;
    process.env.VERCEL = "1";
    assert.equal(bi.buildInfo().deploymentId, "unknown");
    delete process.env.VERCEL;
    delete process.env.VERCEL_ENV;
    assert.equal(bi.buildInfo().deploymentId, "local");
  } finally {
    for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
    Object.assign(process.env, saved);
  }
});

test("provenance names the scope only by an opaque fingerprint", () => {
  const bi = load("lib/build-info.ts");
  const p = load("lib/cost-provenance.ts", { "./build-info": bi, "./db": { readerConnectionString: () => null } });
  const a = p.tenantFingerprint(T);
  assert.match(a, /^[0-9a-f]{12}$/);
  assert.equal(p.tenantFingerprint(T.toUpperCase()), a);
  assert.notEqual(p.tenantFingerprint(OTHER), a);
  const summary = { ledger: { source_at: "2026-12-29T20:00:00.000Z", effective_rows: 7 } };
  const out = p.withProvenance(summary, T, "iad1::abc-123");
  // Dot #780 r1 item 2: the label is the reader client's configured
  // endpoint (none before the first read), not a re-read environment.
  assert.equal(out.provenance.db_label, "db unknown");
  assert.equal(out.provenance.tenant_fp, a);
  assert.equal(out.provenance.request_id, "iad1::abc-123");
  assert.equal(out.provenance.ledger_rows, 7);
  assert.doesNotMatch(JSON.stringify(out.provenance), new RegExp(T));
  // An unsafe header never becomes the request id.
  assert.notEqual(p.safeRequestId("<script>"), "<script>");
});

test("the client discards an answer for another scope and never reads errors as zero", async () => {
  const schemas = load("lib/schemas.ts");
  const client = load("lib/cost-client.ts", { "./schemas": schemas });
  const body = (fp) => ({
    today_usd: 0, week_to_date_usd: 0, lifetime_usd: 0, unattributed_usd: 0, no_run_usd: 0, project_no_run_usd: 0, other_project_usd: 0,
    week_cap_usd: null, fraction_of_week_cap: null, sandbox_limits: [],
    ledger: { status: "no_activity", effective_rows: 0, raw_rows: 0, run_count: 0, work_evidence: 0, paid_evidence: 0,
      source_at: "2026-12-29T20:00:00.000Z" },
    provenance: { deployment_id: "dpl_1", env: "production", commit: "abc1234", db_label: "h/db",
      tenant_fp: fp, request_id: "r", source_at: "2026-12-29T20:00:00.000Z", ledger_rows: 0 },
  });
  const realFetch = global.fetch;
  try {
    global.fetch = async () => ({ ok: true, json: async () => body("aaaaaaaaaaaa") });
    assert.equal((await client.fetchCostFor("aaaaaaaaaaaa")).ledger.status, "no_activity");
    await assert.rejects(client.fetchCostFor("bbbbbbbbbbbb"), /another scope/);
    global.fetch = async () => ({ ok: false, json: async () => ({ status: "unreadable" }) });
    await assert.rejects(client.fetchCostFor("aaaaaaaaaaaa"), /unreadable/);
    global.fetch = async () => ({ ok: true, json: async () => ({ today_usd: 0 }) });
    await assert.rejects(client.fetchCostFor("aaaaaaaaaaaa"), /unreadable/);
    // Dot #780 r1 item 2: same scope, but provenance contradicting the
    // ledger read (other time, other row count) is refused.
    const lying = body("aaaaaaaaaaaa");
    lying.ledger = { ...lying.ledger, effective_rows: 1, source_at: "2026-12-30T20:00:00.000Z" };
    global.fetch = async () => ({ ok: true, json: async () => lying });
    await assert.rejects(client.fetchCostFor("aaaaaaaaaaaa"), /unreadable/);
  } finally {
    global.fetch = realFetch;
  }
  assert.deepEqual([...client.costQueryKey("aaaaaaaaaaaa")], ["cost", "aaaaaaaaaaaa"]);
});

test("the reader's endpoint label comes from the client it built", () => {
  const db = load("lib/db.ts", { "@neondatabase/serverless": { neon: () => async () => [] } });
  const saved = { ...process.env };
  try {
    process.env.MINIONS_DATABASE_URL = "postgresql://u:pw@reader.example.test/neondb";
    assert.equal(db.readerConnectionString(), null);
    db.sql();
    process.env.MINIONS_DATABASE_URL = "postgresql://u:pw@changed.example.test/other";
    // The client is cached; the label stays what the client was built from.
    assert.match(db.readerConnectionString(), /reader\.example\.test/);
  } finally {
    for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
    Object.assign(process.env, saved);
  }
});

test("PR-only work with no runs is unverified, not no activity (Dot #780 r2, real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  await h.db.query("INSERT INTO engineer_runs (tenant_id, pr_url, completed_at) VALUES ($1, 'https://x/pull/1', '2026-12-29T12:00:00Z')", [T]);
  const live = (await runs.tenantSpendSnapshot(T, null)).ledger;
  assert.equal(live.status, "unverified");
  assert.equal(live.run_count, 0); // generic runs unchanged
  assert.equal(live.work_evidence, 1);
  assert.equal(live.paid_evidence, 0); // work, never billing
  assert.equal((await runs.tenantSpendSnapshot(T, new Date("2026-12-29T13:00:00Z"))).ledger.status, "unverified");
  assert.equal((await runs.tenantSpendSnapshot(T, new Date("2026-12-29T11:00:00Z"))).ledger.status, "no_activity");
  // An open hold that has consumed money is billing now, but not for a
  // past cutoff, since when it consumed is unknown.
  await h.db.query("INSERT INTO budget_holds (tenant_id, consumed_usd, status, closed_at) VALUES ($1, 0.2, 'open', NULL)", [T]);
  assert.equal((await runs.tenantSpendSnapshot(T, null)).ledger.status, "missing");
  assert.equal((await runs.tenantSpendSnapshot(T, new Date("2026-12-29T13:00:00Z"))).ledger.status, "unverified");
  await h.db.close();
});

// #772 follow-up (inherited #780 residuals): a negative remainder is shown
// signed, never clipped to zero, and two project rows that resolve to the
// same display name are one line whose spend counts once.
test("an Unattributed correction stays negative so the lines sum to the total (real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  await h.db.query(
    "INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\",\"sandbox_budget_usd\":5}')", [T]);
  await cost(h.db, { project: "demo", usd: 3 });
  await h.db.query(
    "INSERT INTO cost_log (ts, tenant_id, project, cost_usd, payload) VALUES ('2026-12-29T11:00:00Z', $1, NULL, -0.5, '{\"kind\":\"correction\"}')",
    [T]);
  const snap = await runs.tenantSpendSnapshot(T, null);
  assert.equal(snap.lifetime_usd, 2.5);
  assert.equal(snap.sandbox_limits[0].recorded_spend_usd, 3);
  assert.equal(snap.unattributed_usd, -0.5); // was clipped to 0 before
  const lines = snap.sandbox_limits.reduce((a, l) => a + l.recorded_spend_usd, 0);
  assert.ok(Math.abs(lines + snap.unattributed_usd - snap.lifetime_usd) < 1e-9);
  // Sub-cent float dust is zero, never -0.
  const dust = load("lib/runs.ts", { "./db": { sql: () => async () => [{
    today_usd: 0, week_to_date_usd: 0, lifetime_usd: 0.1 + 0.2, weekly_budget_usd: 0,
    sandbox_limits: [{ project: "demo", limit_usd: 5, recorded_spend_usd: 0.3 }],
    effective_rows: 2, raw_rows: 2, run_count: 0, work_evidence: 0, paid_evidence: 0,
    source_at: "2026-12-29T12:00:00Z" }] } });
  assert.ok(Object.is((await dust.tenantSpendSnapshot(T, null)).other_project_usd, 0));
  await h.db.close();
});

test("one display name shared by two rows is one line with no single limit (real SQL, Dot #784 r1)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  // A $5 sandbox 'demo' and a NON-sandbox sibling whose manifest also
  // names it 'demo'; a separate project keeps its own limit.
  await h.db.query(
    "INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\",\"sandbox_budget_usd\":5}')", [T]);
  await h.db.query(
    "INSERT INTO tenant_projects VALUES ($1, 'paid-other', '{\"name\":\"demo\"}')", [T]);
  await h.db.query(
    "INSERT INTO tenant_projects VALUES ($1, 'solo', '{\"name\":\"solo\",\"sandbox_budget_usd\":10}')", [T]);
  await h.db.query(
    "INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\",\"sandbox_budget_usd\":1}')", [OTHER]);
  await cost(h.db, { project: "demo", usd: 3 });
  await cost(h.db, { project: "demo", usd: 4 });
  await cost(h.db, { project: "solo", usd: 1 });
  await cost(h.db, { tenant: OTHER, project: "demo", usd: 99 });
  const expected = [
    { project: "demo", limit_usd: null, shared_projects: 2, recorded_spend_usd: 7 },
    { project: "solo", limit_usd: 10, shared_projects: 1, recorded_spend_usd: 1 },
  ];
  const snap = await runs.tenantSpendSnapshot(T, null);
  assert.deepEqual(snap.sandbox_limits, expected); // counted once, no $5 cap claim
  assert.equal(snap.lifetime_usd, 8);
  assert.equal(snap.unattributed_usd, 0);
  const byName = (rows) => [...rows].sort((x, y) => x.project.localeCompare(y.project));
  assert.deepEqual(byName(await runs.sandboxSpend(T, null)), expected);
  // Replay at a cutoff answers the same way.
  const past = await runs.tenantSpendSnapshot(T, new Date("2026-12-30T00:00:00Z"));
  assert.deepEqual(past.sandbox_limits, expected);
  // The schema carries the absence of a limit, not a number.
  const { CostSummarySchema } = load("lib/schemas.ts", { zod: require("zod") });
  const line = CostSummarySchema.shape.sandbox_limits.element;
  assert.equal(line.safeParse(expected[0]).success, true);
  // The surfaces state the shared name instead of a limit.
  // (Rendered output is checked in spend-display-784-test.cjs.)
  for (const rel of ["components/sidebar/Sidebar.tsx", "components/spend/GroupSection.tsx"]) {
    const src = fs.readFileSync(path.join(WEB, rel), "utf8");
    assert.match(src, /limit_usd === null/);
    assert.match(src, /sharedNameNote\(/);
  }
  await h.db.close();
});

test("cents are one display policy: half a cent of either sign, dust, -0 (Dot #784 r1)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  await h.db.query(
    "INSERT INTO cost_log (ts, tenant_id, project, cost_usd, payload) VALUES ('2026-12-29T11:00:00Z', $1, NULL, -0.005, '{}')",
    [T]);
  const snap = await runs.tenantSpendSnapshot(T, null);
  assert.equal(snap.unattributed_usd, -0.005); // raw, never rounded to -0
  const u = load("lib/unattributed.ts");
  assert.equal(u.hasUnattributed(snap.unattributed_usd), true);
  assert.equal(u.unattributedMoney(snap.unattributed_usd), "-$0.01");
  assert.equal(u.unattributedLabel(snap.unattributed_usd), "Unattributed corrections");
  const detail = runs.foldTenantRunSpend([{ project: null, run_id: null, cost_usd: -0.005 }]);
  assert.equal(u.unattributedMoney(detail.groups[0].unattributed_usd), "-$0.01"); // same answer
  const wc = load("lib/what-changed.ts");
  for (const v of [0.005, -0.005, 0.0049, -0.0049, 0.015, -0.015, 0.001, -0.001, 0, -0, 1e-17, -1e-17, 2.675, -2.675, NaN]) {
    const r = u.roundCents(v);
    assert.ok(Object.is(r, wc.roundCents(v)), `mirror differs at ${v}`);
    assert.ok(!Object.is(r, -0), `-0 at ${v}`);
  }
  assert.equal(u.roundCents(0.005), 0.01);
  assert.equal(u.roundCents(-0.005), -0.01);
  assert.equal(u.roundCents(0.0049), 0);
  assert.equal(u.roundCents(0.015), 0.02);
  assert.equal(u.hasUnattributed(-0.001), false);
  assert.equal(u.unattributedLabel(-0.001), "Unattributed"); // dust is no correction
  await h.db.close();
});

test("the Unattributed line names a negative remainder as corrections", () => {
  const u = load("lib/unattributed.ts");
  assert.equal(u.hasUnattributed(0.004), false);
  assert.equal(u.hasUnattributed(-0.5), true);
  assert.equal(u.unattributedMoney(-0.5), "-$0.50");
  assert.equal(u.unattributedMoney(1.25), "$1.25");
  assert.equal(u.unattributedLabel(-0.5), "Unattributed corrections");
  assert.equal(u.unattributedLabel(0.5), "Unattributed");
  const wc = load("lib/what-changed.ts");
  const line = wc.numbersLine({ sprints_proposed: 1, sprints_approved: 1, sprints_held: 0,
    prs_merged: 0, questions: 0, spend_usd: 2, unattributed_usd: -0.5 });
  assert.match(line, /\$2\.00 spent \(-\$0\.50 with no run recorded \(corrections\)\)/);
  const page = fs.readFileSync(path.join(WEB, "app/hq/spend/page.tsx"), "utf8");
  assert.match(page, /Work exists, but nothing shows that any of it was paid for\./);
  assert.doesNotMatch(page, /Runs exist/);
});

// #790: a founder without a sandbox limit still has named-project spend.
test("projectless and runless totals are distinct signed dimensions (real SQL)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  const runs = load("lib/runs.ts", { "./db": { sql: () => h.tagged } });
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'paid', '{\"name\":\"paid\"}')", [T]);
  await cost(h.db, { project: "paid", usd: 7 });
  await cost(h.db, { project: "paid", run: RUN, usd: 2 });
  await cost(h.db, { project: "", usd: 0.5 });
  await h.db.query("INSERT INTO cost_log (ts, tenant_id, project, run_id, cost_usd, payload) VALUES ('2026-12-29T11:00:00Z',$1,NULL,$2,1.5,'{}'), ('2026-12-29T12:00:00Z',$1,NULL,NULL,-0.25,'{}')", [T, RUN]);
  await cost(h.db, { tenant: OTHER, project: "paid", usd: 99 });
  const snap = await runs.tenantSpendSnapshot(T);
  const detail = await runs.tenantRunSpend(T);
  assert.equal(snap.lifetime_usd, 10.75);
  assert.equal(snap.other_project_usd, 9);
  assert.equal(snap.unattributed_usd, 1.75);
  assert.equal(snap.no_run_usd, 7.25);
  assert.equal(snap.project_no_run_usd, 7);
  assert.equal(detail.groups.find(g => g.project === null).total_usd, snap.unattributed_usd);
  assert.equal(detail.groups.reduce((n,g) => n+g.unattributed_usd,0), snap.no_run_usd);
  assert.equal(detail.total_usd, snap.lifetime_usd);
  const before = await runs.tenantSpendSnapshot(T, new Date("2026-12-29T10:30:00Z"));
  assert.equal(before.unattributed_usd, 0.5);
  assert.equal(before.no_run_usd, 7.5);
  await h.db.close();
});
