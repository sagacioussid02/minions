/* eslint-disable @typescript-eslint/no-require-imports */
// #166, Surface B chat path: the admission spend read must use the canonical
// UTC day bounds (spendWindowBounds), never the database session timezone,
// and a failed tenant read must fail closed (block), never read as $0.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");

function transpile(file) {
  const source = fs.readFileSync(path.join(WEB, file), "utf8");
  return ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
}

function loadRuns(query) {
  const mod = {};
  vm.runInNewContext(transpile("lib/runs.ts"), {
    exports: mod,
    Number, Map, Set, Date, Math, JSON,
    require: (name) => (name === "./db" ? { sql: () => query } : require(name)),
  });
  return mod;
}

function loadCost(runsStub) {
  const mod = {};
  vm.runInNewContext(transpile("lib/agent-chat/cost.ts"), {
    exports: mod,
    JSON, String, Number, Array, Error, Promise, Math, Date,
    process: { env: {} },
    console: { warn() {}, log() {}, error() {} },
    require: (name) => {
      if (name === "../runs") return runsStub;
      if (name === "../db") return { sql: () => async () => [] };
      if (name === "../tenant") return { getTenantId: async () => "tenant-a" };
      return require(name);
    },
  });
  return mod;
}

function utcDayStartIso() {
  const n = new Date();
  return new Date(Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), n.getUTCDate())).toISOString();
}

test("agent-chat spend queries bind the canonical UTC day bound, never DATE_TRUNC", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [{ total: 0 }];
  });
  await runs.agentChatSpendToday("tenant-a");
  await runs.agentChatSpendTodayAllTenants();
  assert.equal(calls.length, 2);
  for (const c of calls) {
    assert.ok(!/DATE_TRUNC/i.test(c.text), `session-timezone bound leaked: ${c.text}`);
    assert.equal(c.values[0], utcDayStartIso());
  }
});

test("real SQL (PGlite): a non-UTC session timezone cannot move the chat spend window", async (t) => {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const db = new PGlite();
  await db.query("SET TIME ZONE 'America/Denver'");
  await db.query(
    "CREATE TABLE cost_log (ts timestamptz, tenant_id text, cost_usd float8, payload jsonb)",
  );
  const day = utcDayStartIso().slice(0, 10);
  const at = (h) => `${day}T${String(h).padStart(2, "0")}:00:00Z`;
  // 03:00Z is inside the UTC day but still yesterday in Denver (Denver's day
  // starts 06:00Z/07:00Z), so a session-local bound would drop the $0.70 row.
  const rows = [
    [at(3), "tenant-a", 0.7, "agent_chat"],
    [at(10), "tenant-a", 0.4, "agent_chat"],
    [at(10), "tenant-b", 0.99, "agent_chat"],
    [at(10), "tenant-a", 5.0, "crew"],
  ];
  for (const [tsv, tid, usd, surface] of rows) {
    await db.query(
      "INSERT INTO cost_log (ts, tenant_id, cost_usd, payload) VALUES ($1, $2, $3, $4::jsonb)",
      [tsv, tid, usd, JSON.stringify({ surface })],
    );
  }
  const tag = async (strings, ...values) => {
    let text = strings[0];
    values.forEach((_, i) => {
      text += `$${i + 1}` + strings[i + 1];
    });
    const res = await db.query(text, values);
    return res.rows;
  };
  const runs = loadRuns(tag);
  const tenantSpend = await runs.agentChatSpendToday("tenant-a");
  assert.ok(Math.abs(tenantSpend - 1.1) < 1e-9, `tenant spend ${tenantSpend} != UTC-window 1.10`);
  const globalSpend = await runs.agentChatSpendTodayAllTenants();
  assert.ok(Math.abs(globalSpend - 2.09) < 1e-9, `global spend ${globalSpend} != UTC-window 2.09`);
  await db.close();
});

// The route admits iff spent < cap (route.ts: spentToday >= cap -> 429).
function admitted(cost, spent) {
  const cap = cost.tenantDailyCap({ founder: false, cost_cap_daily_usd: 1 });
  return spent < cap;
}

test("tenant read failure fails closed: blocked, never admitted as $0", async () => {
  const cost = loadCost({
    agentChatSpendToday: async () => {
      throw new Error("cost_log unavailable");
    },
    agentChatSpendTodayAllTenants: async () => 0,
  });
  const spent = await cost.agentChatSpendTodayUsd();
  assert.equal(spent, Number.POSITIVE_INFINITY);
  assert.equal(admitted(cost, spent), false);
});

test("a successful read of a genuinely empty ledger still admits", async () => {
  const cost = loadCost({
    agentChatSpendToday: async () => 0,
    agentChatSpendTodayAllTenants: async () => 0,
  });
  const spent = await cost.agentChatSpendTodayUsd();
  assert.equal(spent, 0);
  assert.equal(admitted(cost, spent), true);
});

test("a tenant at or over its cap is blocked", async () => {
  for (const settled of [1.0, 1.5]) {
    const cost = loadCost({
      agentChatSpendToday: async () => settled,
      agentChatSpendTodayAllTenants: async () => 0,
    });
    const spent = await cost.agentChatSpendTodayUsd();
    assert.equal(spent, settled);
    assert.equal(admitted(cost, spent), false, `settled ${settled} must block at cap $1`);
  }
});

test("global read failure still fails closed (unchanged posture)", async () => {
  const cost = loadCost({
    agentChatSpendToday: async () => 0,
    agentChatSpendTodayAllTenants: async () => {
      throw new Error("cost_log unavailable");
    },
  });
  assert.equal(await cost.agentChatSpendTodayAllTenantsUsd(), Number.POSITIVE_INFINITY);
});
