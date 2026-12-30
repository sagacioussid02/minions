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

// RCA-3 S1: the display buckets must partition the lifetime total. The
// per-project lines count only their own rows (no OR-NULL fold-in — that
// is the Python cap guard's #166 semantics, not display), and whatever
// they don't cover surfaces as unattributed_usd so parts sum to whole.
const SNAPSHOT_ROW = {
  today_usd: 0,
  week_to_date_usd: 0,
  lifetime_usd: 5.05,
  no_project_usd: 0.14, no_run_usd: 0.21, project_no_run_usd: 0.07,
  weekly_budget_usd: 75,
  sandbox_limits: [
    { project: "hello-minions", limit_usd: 25, recorded_spend_usd: 3.02 },
    { project: "ts-tally", limit_usd: 25, recorded_spend_usd: 1.32 },
    { project: "go-tally", limit_usd: 25, recorded_spend_usd: 0.57 },
  ],
  effective_rows: 12,
  raw_rows: 12,
  run_count: 4,
  work_evidence: 0,
  paid_evidence: 1,
  source_at: "2026-12-29T20:00:00Z",
};

test("snapshot per-project lines plus Unattributed sum to the lifetime total", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [SNAPSHOT_ROW];
  });
  const snap = await runs.tenantSpendSnapshot("tenant-a");
  const lines = snap.sandbox_limits.reduce((a, l) => a + l.recorded_spend_usd, 0);
  assert.ok(Math.abs(snap.unattributed_usd - 0.14) < 1e-9);
  assert.ok(Math.abs(lines + snap.unattributed_usd - snap.lifetime_usd) < 1e-9);
  // The display join must not fold NULL-project rows into every line.
  assert.doesNotMatch(calls[0].text, /OR c\.project IS NULL/);
  // One line per display name (#772 follow-up), joined on that name.
  // Collapsed by name over ALL tenant rows before the sandbox filter.
  assert.match(calls[0].text, /project_names AS[\s\S]*GROUP BY 1[\s\S]*sandbox_projects AS/);
  assert.match(calls[0].text, /c\.project = sp\.project/);
});

test("snapshot with no unattributed spend reports zero, not a remainder", async () => {
  const row = {
    ...SNAPSHOT_ROW,
    lifetime_usd: 4.91,
    no_project_usd: 0, no_run_usd: 0.07, project_no_run_usd: 0.07,
  };
  const runs = loadRuns(async () => [row]);
  const snap = await runs.tenantSpendSnapshot("tenant-a");
  assert.equal(snap.unattributed_usd, 0);
  const lines = snap.sandbox_limits.reduce((a, l) => a + l.recorded_spend_usd, 0);
  assert.ok(Math.abs(lines + snap.unattributed_usd - snap.lifetime_usd) < 1e-9);
});

test("sandboxSpend lines count only each project's own rows", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [];
  });
  await runs.sandboxSpend("tenant-a");
  assert.doesNotMatch(calls[0].text, /OR c\.project IS NULL/);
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

// Spend detail (#563): the run-level drill-down reads the same ledger as
// the snapshot, so its groups must reconcile with the snapshot's lines —
// per project, and in total — with the snapshot's Unattributed remainder
// landing in the null-project group.
const TENANT_ROWS = [
  { project: "hello-minions", run_id: "r-h1", title: "Sprint task: pricing page", kind: "sprint_task", state: "succeeded", at: "2026-12-19T10:00:00.000Z", cost_usd: 2.5, pr_number: 79, pr_url: "https://github.com/acme/site/pull/79", pr_state: "merged" },
  { project: "hello-minions", run_id: "r-h2", title: "Plan sprint 4", kind: "plan", state: "succeeded", at: "2026-12-19T09:00:00.000Z", cost_usd: 0.52, pr_number: null, pr_url: null, pr_state: null },
  { project: "ts-tally", run_id: "r-t1", title: "PR #3 in ts-tally", kind: "pr", state: "waiting", at: "2026-12-18T09:00:00.000Z", cost_usd: 1.32, pr_number: 3, pr_url: "https://github.com/acme/ts/pull/3", pr_state: "open" },
  { project: "go-tally", run_id: "r-g1", title: "Nightly job", kind: "job", state: "failed", at: "2026-12-18T08:00:00.000Z", cost_usd: 0.5, pr_number: null, pr_url: null, pr_state: null },
  { project: "go-tally", run_id: null, title: null, kind: null, state: null, at: null, cost_usd: 0.07, pr_number: null, pr_url: null, pr_state: null },
  { project: null, run_id: null, title: null, kind: null, state: null, at: null, cost_usd: 0.14, pr_number: null, pr_url: null, pr_state: null },
];

test("tenant run spend groups reconcile with the snapshot lines", async () => {
  const runs = loadRuns(async (strings) => {
    const text = strings.join("?");
    return text.includes("sandbox_limits") ? [SNAPSHOT_ROW] : TENANT_ROWS;
  });
  const snap = await runs.tenantSpendSnapshot("tenant-a");
  const detail = await runs.tenantRunSpend("tenant-a");
  assert.ok(Math.abs(detail.total_usd - snap.lifetime_usd) < 1e-9);
  for (const line of snap.sandbox_limits) {
    const g = detail.groups.find((x) => x.project === line.project);
    assert.ok(g, `group for ${line.project}`);
    assert.ok(Math.abs(g.total_usd - line.recorded_spend_usd) < 1e-9, line.project);
    const parts = g.runs.reduce((a, r) => a + r.cost_usd, 0) + g.unattributed_usd;
    assert.ok(Math.abs(parts - g.total_usd) < 1e-9, `${line.project} parts`);
  }
  const unattributed = detail.groups[detail.groups.length - 1];
  assert.equal(unattributed.project, null);
  assert.ok(Math.abs(unattributed.total_usd - snap.unattributed_usd) < 1e-9);
  const hello = detail.groups.find((x) => x.project === "hello-minions");
  assert.deepEqual([...hello.runs.map((r) => r.cost_usd)], [2.5, 0.52]);
  assert.equal(hello.runs[0].pr_state, "merged");
  assert.equal(hello.runs[0].pr_number, 79);
  const go = detail.groups.find((x) => x.project === "go-tally");
  assert.ok(Math.abs(go.unattributed_usd - 0.07) < 1e-9);
});

test("tenant run spend with no rows reads zero, not a guess", async () => {
  const runs = loadRuns(async () => []);
  const detail = await runs.tenantRunSpend("tenant-a");
  assert.equal(detail.total_usd, 0);
  assert.equal(detail.groups.length, 0);
});

// The per-run aggregations must apply the canonical effective-entry
// predicate: an estimate superseded by a final never counts, here or in
// the snapshot — otherwise the drill-down sums above the card's lines.
test("per-run spend queries exclude superseded estimates", async () => {
  const texts = [];
  const runs = loadRuns(async (strings) => {
    texts.push(strings.join("?"));
    return [];
  });
  await runs.projectSpend("tenant-a", "demo-site");
  await runs.tenantRunSpend("tenant-a");
  assert.equal(texts.length, 2);
  for (const t of texts) assert.match(t, /supersedes/);
});

test("tenant run spend sums each ledger row before one-row PR enrichment", async () => {
  let query = "";
  const runs = loadRuns(async (strings) => {
    query = strings.join("?");
    return [];
  });
  await runs.tenantRunSpend("tenant-a");
  const [ledger, enrichment] = query.split(/\)\s*SELECT g\.project/);
  assert.match(ledger, /SUM\(c\.cost_usd\)/);
  assert.match(ledger, /GROUP BY NULLIF\(c\.project, ''\), c\.run_id/);
  assert.doesNotMatch(ledger, /\b(?:engineer_runs|JOIN runs)\b/);
  assert.match(enrichment, /er\.tenant_id = \? AND er\.decision_id = r\.subject->>'decision_id'/);
  assert.match(enrichment, /er\.task_key = r\.subject->>'task_id'/);
  assert.match(enrichment, /HAVING COUNT\(\*\) = 1\s*\) engineer/);
  assert.match(enrichment, /HAVING COUNT\(\*\) = 1\s*\) child/);
});

// #559: in the as-of (Replay) queries, the final that suppresses an
// estimate must itself exist at or before asOf — otherwise an estimate
// vanishes from a past view as soon as its final lands later. The mock
// harness cannot execute SQL, so this pins the emitted predicate: every
// superseding-final EXISTS in an as-of query carries the f.ts cutoff
// bound to the same asOf value, guarded by IS NULL so the live
// (null-cutoff) behavior is unchanged.
test("as-of spend queries cut off the superseding final at asOf too (#559)", async () => {
  const asOf = new Date("2026-12-20T10:05:00.000Z");
  const snapshotCalls = [];
  const runs = loadRuns(async (strings, ...values) => {
    snapshotCalls.push({ text: strings.join("?"), values });
    return [SNAPSHOT_ROW];
  });
  await runs.tenantSpendSnapshot("tenant-a", asOf);
  assert.equal(snapshotCalls.length, 1);
  const snapText = snapshotCalls[0].text;
  const snapExists = snapText.split("EXISTS").slice(1);
  assert.equal(snapExists.length, 2); // cost_totals + sandbox_limits
  for (const seg of snapExists) {
    assert.match(seg, /f\.ts <= \?::timestamptz/, seg.slice(0, 200));
  }
  // asOf binds: outer row + superseding final, in both subqueries (8),
  // plus #772's evidence at the same cutoff: raw rows, runs, engineer
  // runs and consumed holds (2 each) and the source time (1).
  assert.equal(snapshotCalls[0].values.filter((v) => v === asOf).length, 17);

  const sandboxCalls = [];
  const runs2 = loadRuns(async (strings, ...values) => {
    sandboxCalls.push({ text: strings.join("?"), values });
    return [];
  });
  await runs2.sandboxSpend("tenant-a", asOf);
  assert.equal(sandboxCalls.length, 1);
  const sbExists = sandboxCalls[0].text.split("EXISTS").slice(1);
  assert.equal(sbExists.length, 1);
  assert.match(sbExists[0], /f\.ts <= \?::timestamptz/);
  assert.equal(sandboxCalls[0].values.filter((v) => v === asOf).length, 4);

  // Live path (asOf null): the EXISTS keeps the IS NULL guard, so a null
  // cutoff still suppresses on any final — behavior unchanged.
  const liveCalls = [];
  const runs3 = loadRuns(async (strings, ...values) => {
    liveCalls.push({ text: strings.join("?"), values });
    return [];
  });
  await runs3.sandboxSpend("tenant-a");
  assert.match(liveCalls[0].text, /\(\?::timestamptz IS NULL OR f\.ts <= \?::timestamptz\)/);
});

// I-4b task 5: live budget holds are read with their tenant and shown apart
// from spend; a missing table (before migration 0067) means no holds.
test("live holds are read for the tenant, open and unknown only", async () => {
  const calls = [];
  const runs = loadRuns(async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [
      { id: "h-1", project: "demo-site", operation: "beta.discovery", status: "open",
        reason: null, held_usd: "0.40", created_at: new Date("2026-12-28T10:00:00Z") },
      { id: "h-2", project: "demo-site", operation: "beta.refresh", status: "unknown",
        reason: "timed out", held_usd: 0.25, created_at: "2026-12-28T09:00:00Z" },
    ];
  });
  const out = await runs.tenantLiveHolds("tenant-a");
  assert.equal(out.unreadable, false);
  assert.equal(out.holds.length, 2);
  assert.equal(out.holds[0].held_usd, 0.4);
  assert.equal(out.holds[1].status, "unknown");
  assert.match(calls[0].text, /FROM budget_holds h/);
  assert.match(calls[0].text, /h\.tenant_id = \?::uuid AND h\.status IN \('open', 'unknown'\)/);
  // #166: held is read from the ledger rows stamped with the hold, never
  // from the stored gross consumed_usd.
  assert.match(calls[0].text, /payload->>'hold_id' = h\.id::text/);
  assert.match(calls[0].text, /payload->>'lineage' IS DISTINCT FROM 'ambiguous'/);
  assert.match(calls[0].text, /f\.payload->>'lineage' = 'verified'/);
  assert.doesNotMatch(calls[0].text, /consumed_usd/);
  assert.doesNotMatch(calls[0].text, /'corrects'/);
  assert.deepEqual([...calls[0].values], ["tenant-a"]);
});

test("no holds table yet reads as no holds; any other failure says unreadable", async () => {
  const missing = loadRuns(async () => {
    throw Object.assign(new Error("relation does not exist"), { code: "42P01" });
  });
  assert.deepEqual(JSON.parse(JSON.stringify(await missing.tenantLiveHolds("t"))), {
    holds: [],
    unreadable: false,
  });
  const broken = loadRuns(async () => {
    throw new Error("connection reset");
  });
  assert.equal((await broken.tenantLiveHolds("t")).unreadable, true);
});
