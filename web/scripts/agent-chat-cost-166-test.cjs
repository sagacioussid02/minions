/* eslint-disable @typescript-eslint/no-require-imports */
// #166, Surface B chat path: the admission spend read must use the canonical
// UTC day bounds (spendWindowBounds), never the database session timezone,
// and a failed tenant read must fail closed (block), never read as $0.
// r2: an UNKNOWN total (missing aggregate row, or a nonfinite SUM from a
// NaN/±Infinity cost row in the unconstrained DOUBLE PRECISION column) must
// also fail closed — the display helper num() maps those to 0, so the two
// admission aggregates validate their row themselves; the POST route then
// answers a distinct 503 (spend unverifiable), never the known-cap 429,
// and both reads share one admission instant so they can't straddle
// UTC midnight into different days.
// r3: the raw aggregate value is validated before conversion. The Neon
// driver parses float8 (OID 701) with parseFloat and both admission
// queries cast ::float8, so a real total is always a JS number; shapes
// Number() would coerce to a finite 0 ('', whitespace, false, [], [0],
// '0x0') are malformed adapter values and must throw, not admit.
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

// ---------------------------------------------------------------------------
// r2: nonfinite / malformed admission aggregates, one window, honest 503.
// ---------------------------------------------------------------------------

function pgliteTag(db) {
  return async (strings, ...values) => {
    let text = strings[0];
    values.forEach((_, i) => {
      text += `$${i + 1}` + strings[i + 1];
    });
    const res = await db.query(text, values);
    return res.rows;
  };
}

async function pgliteCostLog(t, seed) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    return null;
  }
  const db = new PGlite();
  await db.query(
    "CREATE TABLE cost_log (ts timestamptz, tenant_id text, cost_usd float8, payload jsonb)",
  );
  const day = utcDayStartIso().slice(0, 10);
  for (const [tid, costExpr, surface] of seed) {
    // costExpr is a test-controlled SQL literal ("0.40", "'NaN'::float8", …).
    await db.query(
      `INSERT INTO cost_log (ts, tenant_id, cost_usd, payload) VALUES ('${day}T10:00:00Z', '${tid}', ${costExpr}, '{"surface":"${surface}"}'::jsonb)`,
    );
  }
  return db;
}

test("real SQL (PGlite): a NaN cost row makes the tenant admission read throw, not read $0", async (t) => {
  const db = await pgliteCostLog(t, [
    ["tenant-a", "0.40", "agent_chat"],
    ["tenant-a", "'NaN'::float8", "agent_chat"],
  ]);
  if (!db) return t.skip("PGlite not installed");
  const runs = loadRuns(pgliteTag(db));
  await assert.rejects(() => runs.agentChatSpendToday("tenant-a"), /nonfinite/);
  await db.close();
});

test("real SQL (PGlite): a +Infinity cost row makes the tenant admission read throw", async (t) => {
  const db = await pgliteCostLog(t, [["tenant-a", "'Infinity'::float8", "agent_chat"]]);
  if (!db) return t.skip("PGlite not installed");
  const runs = loadRuns(pgliteTag(db));
  await assert.rejects(() => runs.agentChatSpendToday("tenant-a"), /nonfinite/);
  await db.close();
});

test("real SQL (PGlite): NaN / +Infinity rows make the global admission read throw", async (t) => {
  for (const bad of ["'NaN'::float8", "'Infinity'::float8", "'-Infinity'::float8"]) {
    const db = await pgliteCostLog(t, [["tenant-b", bad, "agent_chat"]]);
    if (!db) return t.skip("PGlite not installed");
    const runs = loadRuns(pgliteTag(db));
    await assert.rejects(() => runs.agentChatSpendTodayAllTenants(), /nonfinite/);
    await db.close();
  }
});

test("real SQL (PGlite): finite signed corrections pass through the admission reads at face value", async (t) => {
  const db = await pgliteCostLog(t, [
    ["tenant-a", "1.25", "agent_chat"],
    ["tenant-a", "-0.25", "agent_chat"],
  ]);
  if (!db) return t.skip("PGlite not installed");
  const runs = loadRuns(pgliteTag(db));
  assert.ok(Math.abs((await runs.agentChatSpendToday("tenant-a")) - 1.0) < 1e-9);
  await db.close();
});

test("malformed or absent aggregate rows throw instead of reading as $0", async () => {
  for (const rows of [[], [{ total: null }], [{ total: "not-a-number" }], [{ total: NaN }]]) {
    const runs = loadRuns(async () => rows);
    await assert.rejects(() => runs.agentChatSpendToday("tenant-a"));
    await assert.rejects(() => runs.agentChatSpendTodayAllTenants());
  }
});

test("one admission window: both reads bind the dayStart of the shared instant", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push(values);
    return [{ total: 0 }];
  });
  const asOf = new Date("2027-06-15T23:59:59.500Z");
  await runs.agentChatSpendToday("tenant-a", asOf);
  await runs.agentChatSpendTodayAllTenants(asOf);
  assert.equal(calls.length, 2);
  assert.equal(calls[0][0], "2027-06-15T00:00:00.000Z");
  assert.equal(calls[1][0], calls[0][0]);
});

// --- Route level: the real POST route + real cost.ts + real runs.ts, with
// only the provider, thread store and tenant lookup stubbed. Blocked means
// HTTP 503 with no spend figure and zero provider calls / thread writes.

function loadRoute({ runsQuery, calls }) {
  const runs = loadRuns(runsQuery);
  const cost = (() => {
    const mod = {};
    vm.runInNewContext(transpile("lib/agent-chat/cost.ts"), {
      exports: mod,
      JSON, String, Number, Array, Error, Promise, Math, Date,
      process: { env: {} },
      console: { warn() {}, log() {}, error() {} },
      require: (name) => {
        if (name === "../runs") return runs;
        if (name === "../db")
          return {
            sql: () => async (strings) =>
              strings.join(" ").includes("agent_chat_messages") ? [{ n: 0 }] : [],
          };
        if (name === "../tenant") return { getTenantId: async () => "tenant-a" };
        return require(name);
      },
    });
    return mod;
  })();
  const mod = {};
  vm.runInNewContext(transpile("app/api/agents/[agent_id]/chat/route.ts"), {
    exports: mod,
    JSON, String, Number, Array, Error, Promise, Math, Date,
    process: { env: { ANTHROPIC_API_KEY: "test-key" } },
    console: { warn() {}, log() {}, error() {} },
    require: (name) => {
      if (name === "next/server")
        return {
          NextResponse: {
            json: (body, init) => ({
              status: init?.status ?? 200,
              headers: init?.headers ?? {},
              body,
            }),
          },
        };
      if (name === "@/lib/agent-chat/cost") return cost;
      if (name === "@/lib/agent-chat/chat")
        return {
          respond: async () => {
            calls.respond += 1;
            return { text: "ok", model: "haiku", promptTokens: 1, responseTokens: 1 };
          },
          fallbackKey: () => null,
          freeFallbackAllowed: () => false,
        };
      if (name === "@/lib/agent-chat/context") return { buildAgentContext: async () => ({}) };
      if (name === "@/lib/agent-chat/repo")
        return {
          getThread: async () => null,
          createThread: async () => {
            calls.createThread += 1;
            return { id: "thread-1", agent_id: "po-test" };
          },
          listMessages: async () => [],
          appendMessage: async (m) => {
            calls.appendMessage += 1;
            return { id: "msg-1", ...m };
          },
        };
      if (name === "@/lib/agent-chat/roster")
        return {
          parseAgentId: (id) =>
            id === "po-test" ? { project: null, role: "product_owner" } : null,
        };
      if (name === "@/lib/agent-chat/schemas")
        return {
          ChatPostBodySchema: { parse: (b) => b },
          ChatPostResponseSchema: { parse: (p) => p },
          AgentChatMessageSchema: { parse: (m) => m },
        };
      if (name === "@/lib/db") return { sql: () => async () => [] };
      if (name === "@/lib/tenant")
        return {
          getCurrentTenant: async () => ({
            founder: false,
            cost_cap_daily_usd: 1,
            tenant_id: "tenant-a",
          }),
        };
      return require(name);
    },
  });
  return mod;
}

function post(route) {
  return route.POST(
    { json: async () => ({ message: "hi" }) },
    { params: Promise.resolve({ agent_id: "po-test" }) },
  );
}

function assertUnavailable(res, calls) {
  assert.equal(res.status, 503);
  assert.match(res.body.error, /temporarily unavailable/);
  assert.ok(!("spent_today_usd" in res.body), "unavailable body must carry no spend figure");
  assert.ok(!/\$/.test(JSON.stringify(res.body)), "unavailable body must carry no $ figure");
  assert.equal(calls.respond, 0, "no provider call");
  assert.equal(calls.createThread, 0, "no thread write");
  assert.equal(calls.appendMessage, 0, "no message write");
}

test("route: NaN / +Infinity in the TENANT sum -> 503 unavailable, zero provider calls/writes", async (t) => {
  for (const bad of ["'NaN'::float8", "'Infinity'::float8"]) {
    const db = await pgliteCostLog(t, [
      ["tenant-a", "0.40", "agent_chat"],
      ["tenant-a", bad, "agent_chat"],
    ]);
    if (!db) return t.skip("PGlite not installed");
    const calls = { respond: 0, createThread: 0, appendMessage: 0 };
    const route = loadRoute({ runsQuery: pgliteTag(db), calls });
    assertUnavailable(await post(route), calls);
    await db.close();
  }
});

test("route: NaN / +Infinity in the GLOBAL sum -> 503 unavailable, zero provider calls/writes", async (t) => {
  for (const bad of ["'NaN'::float8", "'Infinity'::float8"]) {
    const db = await pgliteCostLog(t, [["tenant-b", bad, "agent_chat"]]);
    if (!db) return t.skip("PGlite not installed");
    const calls = { respond: 0, createThread: 0, appendMessage: 0 };
    const route = loadRoute({ runsQuery: pgliteTag(db), calls });
    const res = await post(route);
    assertUnavailable(res, calls);
    assert.match(res.body.error, /service-wide spend could not be verified/);
    await db.close();
  }
});

test("route: a failed spend read -> 503 unavailable with no spend figure (not the midnight-cap 429)", async () => {
  const calls = { respond: 0, createThread: 0, appendMessage: 0 };
  const route = loadRoute({
    runsQuery: async () => {
      throw new Error("cost_log unavailable");
    },
    calls,
  });
  const res = await post(route);
  assertUnavailable(res, calls);
  assert.ok(!/Resets at midnight/.test(res.body.error), "must not blame a midnight reset");
});

test("route: a genuinely empty ledger still admits (200, provider called once)", async (t) => {
  const db = await pgliteCostLog(t, []);
  if (!db) return t.skip("PGlite not installed");
  const calls = { respond: 0, createThread: 0, appendMessage: 0 };
  const route = loadRoute({ runsQuery: pgliteTag(db), calls });
  const res = await post(route);
  assert.equal(res.status, 200);
  assert.equal(calls.respond, 1);
  assert.equal(calls.createThread, 1);
  await db.close();
});

// ---------------------------------------------------------------------------
// r3: malformed adapter shapes. Each shape, in each read, is one of Dot's
// 12 probes: an actual POST through the real route + cost.ts + runs.ts
// with only the SQL adapter stubbed. Refusal = 503, no spend figure, zero
// provider calls / thread writes / message writes.
// ---------------------------------------------------------------------------

const MALFORMED_TOTALS = [
  ["empty string", ""],
  ["whitespace string", "   "],
  ["boolean false", false],
  ["empty array", []],
  ["one-element array", [0]],
  ["hex string", "0x0"],
];

// The two admission queries differ by the tenant predicate; the stub
// answers per query text so one read can be malformed while the other
// returns a genuine zero.
function perReadQuery(malformedScope, total) {
  return async (strings) =>
    (strings.join(" ").includes("tenant_id") ? "tenant" : "global") === malformedScope
      ? [{ total }]
      : [{ total: 0 }];
}

test("r3 runs-level: malformed adapter shapes throw as malformed in both admission reads", async () => {
  for (const [label, total] of MALFORMED_TOTALS) {
    const runs = loadRuns(async () => [{ total }]);
    await assert.rejects(
      () => runs.agentChatSpendToday("tenant-a"),
      /malformed/,
      `tenant read must reject ${label}`,
    );
    await assert.rejects(
      () => runs.agentChatSpendTodayAllTenants(),
      /malformed/,
      `global read must reject ${label}`,
    );
  }
});

test("route r3: malformed TENANT total -> 503 unavailable, zero provider calls/writes (6 probes)", async () => {
  for (const [label, total] of MALFORMED_TOTALS) {
    const calls = { respond: 0, createThread: 0, appendMessage: 0 };
    const route = loadRoute({ runsQuery: perReadQuery("tenant", total), calls });
    const res = await post(route);
    assertUnavailable(res, calls);
    assert.match(
      res.body.error,
      /today's spend could not be verified/,
      `${label}: tenant-scope 503 expected`,
    );
  }
});

test("route r3: malformed GLOBAL total -> 503 unavailable, zero provider calls/writes (6 probes)", async () => {
  for (const [label, total] of MALFORMED_TOTALS) {
    const calls = { respond: 0, createThread: 0, appendMessage: 0 };
    const route = loadRoute({ runsQuery: perReadQuery("global", total), calls });
    const res = await post(route);
    assertUnavailable(res, calls);
    assert.match(
      res.body.error,
      /service-wide spend could not be verified/,
      `${label}: global-scope 503 expected`,
    );
  }
});

test("route r3: finite signed corrections still admit at face value (real SQL)", async (t) => {
  const db = await pgliteCostLog(t, [
    ["tenant-a", "0.50", "agent_chat"],
    ["tenant-a", "-0.25", "agent_chat"],
  ]);
  if (!db) return t.skip("PGlite not installed");
  const calls = { respond: 0, createThread: 0, appendMessage: 0 };
  const route = loadRoute({ runsQuery: pgliteTag(db), calls });
  const res = await post(route);
  assert.equal(res.status, 200);
  assert.equal(calls.respond, 1);
  assert.equal(calls.createThread, 1);
  await db.close();
});

test("route: finite spend exactly at cap -> the known-cap 429, byte-identical", async (t) => {
  const db = await pgliteCostLog(t, [
    ["tenant-a", "0.5", "agent_chat"],
    ["tenant-a", "0.5", "agent_chat"],
  ]);
  if (!db) return t.skip("PGlite not installed");
  const calls = { respond: 0, createThread: 0, appendMessage: 0 };
  const route = loadRoute({ runsQuery: pgliteTag(db), calls });
  const res = await post(route);
  assert.equal(res.status, 429);
  // Field-wise (not deepEqual): the body was built inside the vm realm, so
  // its prototype differs from this realm's Object.prototype.
  assert.deepEqual(Object.keys(res.body).sort(), ["cap_usd", "error", "spent_today_usd"]);
  assert.equal(
    res.body.error,
    "agent chat is over your daily spend cap ($1.0000 of $1.00). Resets at midnight UTC.",
  );
  assert.equal(res.body.spent_today_usd, 1);
  assert.equal(res.body.cap_usd, 1);
  assert.equal(calls.respond, 0);
  assert.equal(calls.createThread, 0);
  assert.equal(calls.appendMessage, 0);
  await db.close();
});
