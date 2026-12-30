/* eslint-disable @typescript-eslint/no-require-imports */
// #534: HQ reported zero open PRs while a crew-authored dossier PR sat
// open on GitHub awaiting the owner. The dossier PR is opened by the
// dossier flow itself, so it has no engineer run — and the open-PR read
// model (openPrRows, the one source for both the PRs list and the Home
// counter) read engineer runs only, defining the dossier PR out of the
// set. The set now derives from GitHub's lifecycle fact via both sync
// projections: pr_state on engineer runs and status on dossier drafts.
// The dossier_merge decision rides along as the approval fact Minions
// owns; it never filters GitHub's state.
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
    exports: mod,
    Date,
    console,
    process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

function loadQueries(fakeSql) {
  return loadModule("lib/queries.ts", {
    "./incident-brief": {},
    "./pr-verification": loadModule("lib/pr-verification.ts"),
    "./db": { sql: () => fakeSql },
    "./runs": loadModule("lib/runs.ts", { "./db": { sql: () => fakeSql } }),
    "./tenant": { getTenantId: async () => "tenant-a", getCurrentTenant: async () => ({}) },
    "./schemas": {},
    "./roles": { tierFor: () => "engineering" },
    "./activity-renderer": { describe: () => "", deepLinks: () => [] },
    "./error-presentation": { humanizeEventName: (n) => n },
    "./card-plan": loadModule("lib/card-plan.ts"),
    "./roster": { configuredAgentRoster: () => [] },
    "./agent-activity": loadModule("lib/agent-activity.ts"),
    "./agent-work": loadModule("lib/agent-work.ts"),
    "./settings": { normalizeTeam: () => null },
    "./team": { rowsOnSeats: (rows) => rows, seatKey: (role, project) => `${role}@${project ?? "shared"}` },
    "./meetings/rituals": {}, "./meetings/format": {},
    "./sentry": loadModule("lib/sentry.ts"),
  });
}

// A fake tenant database: the open-PR queries return the given rows, and
// the headline-counters query echoes back the open_prs value the code
// computed from them (it is interpolated into that query first).
function fakeSql({ engineerRows = [], dossierRows = [] } = {}) {
  return async (strings, ...values) => {
    const text = strings.join("?");
    if (text.includes("pending_approvals")) {
      return [
        {
          open_prs: values[0],
          pending_approvals: 1,
          agents_active_5min: 0,
          queued_fixes: 0,
          merged_at: [],
        },
      ];
    }
    if (text.includes("FROM engineer_runs") && text.includes("FROM dossier_drafts")) return [...engineerRows, ...dossierRows];
    throw new Error(`unexpected query: ${text.slice(0, 80)}`);
  };
}

const engineerRow = {
  project: "demo",
  pr_url: "https://github.com/acme/demo/pull/7",
  completed_at: new Date("2026-12-18T10:00:00Z"),
  payload: {
    pr_title: "feat: add formatMoney helper",
    branch_name: "feat/format-money",
    review_status: "crew_approved",
    ci_conclusion: "success",
    // Written by pr_sync on every confirmed pass (PR 5 task 1): a row
    // carrying sync's fields carries its sync timestamp too.
    last_synced_at: "2026-12-19T09:05:00Z",
  },
  decision_summary: "Sprint 0 proposal for demo",
  project_repo: "acme/demo",
  kind: "implementation",
  pr_state: "open", candidate: true,
  decision_id: null,
  decision_status: null,
  dossier_blocked: null,
};

const dossierRow = (decisionStatus, overrides = {}) => ({
  project: "demo",
  pr_url: "https://github.com/acme/demo/pull/3",
  completed_at: new Date("2026-12-19T09:00:00Z"),
  payload: null,
  gh_pr_state: null, candidate: true,
  decision_summary: null,
  project_repo: "acme/demo",
  kind: "dossier",
  decision_id: "11111111-1111-1111-1111-111111111111",
  decision_status: decisionStatus,
  dossier_blocked: null,
  ...overrides,
});

test("#534: the dossier PR is in the open-PR set while its decision is pending", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [engineerRow], dossierRows: [dossierRow("pending")] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs.length, 2);
  const dossier = prs.find((p) => p.kind === "dossier");
  assert.ok(dossier, "dossier PR listed");
  assert.equal(dossier.prNumber, 3);
  assert.equal(dossier.prUrl, "https://github.com/acme/demo/pull/3");
  assert.equal(dossier.approvalState, "waiting");
  assert.equal(dossier.decisionId, "11111111-1111-1111-1111-111111111111");
  // No synced title exists for a dossier PR: the title is absent, never
  // a substituted summary or an invented string.
  assert.equal(dossier.title, null);
  // A dossier PR is not routed through crew review policy.
  assert.equal(dossier.reviewStatus, null);
  assert.equal(dossier.ci, null);
});

test("#793: the Home counter excludes unsynced dossier PRs — counter and list agree", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [engineerRow], dossierRows: [dossierRow("pending")] }));
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#793: a tenant whose only dossier PR is unsynced counts zero", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("pending")] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs.length, 1);
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 0);
});

test("#534: after the owner approves, the row shows approved and stays counted", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("approved", { gh_pr_state: "open", payload: {last_synced_at: "2026-12-19T09:05:00Z", pr_title: "Dossier"} })] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs[0].approvalState, "approved");
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#534: after the owner declines, the row shows declined and stays counted until GitHub closes it", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("rejected", { gh_pr_state: "open", payload: {last_synced_at: "2026-12-19T09:05:00Z", pr_title: "Dossier"} })] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs[0].approvalState, "declined");
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#534: a blocked dossier merge surfaces its reason", async () => {
  const queries = loadQueries(
    fakeSql({
      engineerRows: [],
      dossierRows: [dossierRow("approved", { dossier_blocked: "the PR changes more than the dossier file" })],
    }),
  );
  const prs = await queries.listOpenPrs();
  assert.equal(prs[0].blockedReason, "the PR changes more than the dossier file");
});

test("#534 + #169: a dossier reference on another repo is listed, marked, and not counted", async () => {
  const foreign = dossierRow("pending", { pr_url: "https://github.com/someone-else/demo/pull/3" });
  const queries = loadQueries(fakeSql({ engineerRows: [engineerRow], dossierRows: [foreign] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs.length, 2);
  const dossier = prs.find((p) => p.kind === "dossier");
  assert.ok(dossier.unverifiedReason, "foreign dossier reference is unverified");
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#534: an engineer PR is unchanged — synced title, no approval state", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [engineerRow], dossierRows: [] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs.length, 1);
  assert.equal(prs[0].kind, "implementation");
  assert.equal(prs[0].title, "feat: add formatMoney helper");
  assert.equal(prs[0].approvalState, null);
  assert.equal(prs[0].decisionId, null);
});

test("#534: the PRs page renders the waiting state, the decision link, and the honest title absence", () => {
  const page = fs.readFileSync(path.join(__dirname, "..", "app", "hq", "prs", "page.tsx"), "utf8");
  assert.match(page, /Waiting for your approval/);
  assert.match(page, /\/hq\/decisions\/\$\{pr\.decisionId\}/);
  assert.match(page, /Not synced yet/);
});

// #793: proof, not a local status. Duplicate aliases collapse; later
// verified terminal observation defeats the old open row.
test("canonical PR identity and latest successful observation drive both counts", async () => {
  const synced = dossierRow("pending", { gh_pr_state: "open", payload: { last_synced_at: "2026-12-19T10:00:00Z", pr_title: "Dossier" } });
  const retry = { ...engineerRow, pr_url: "https://github.com/ACME/DEMO/pull/7?from=retry" };
  const closed = { ...engineerRow, pr_state: "merged", candidate: false, payload: {...engineerRow.payload, last_synced_at: "2026-12-20T10:00:00Z"} };
  const unknown = dossierRow("pending", { pr_url: "https://github.com/acme/demo/pull/4", gh_pr_state: "open", payload: {last_synced_at: "invalid"} });
  const q = loadQueries(fakeSql({engineerRows: [engineerRow,retry,closed], dossierRows: [synced,unknown]}));
  const prs = await q.listOpenPrs();
  assert.equal(prs.length, 2);
  assert.equal(prs.find(p => p.prNumber === 3).title, "Dossier");
  assert.equal(prs.find(p => p.prNumber === 4).syncConfirmed, false);
  assert.equal((await q.headlineCounters()).open_prs, 1);
  const q2 = loadQueries(fakeSql({engineerRows: [engineerRow,retry]}));
  assert.equal((await q2.headlineCounters()).open_prs, 1);
  assert.equal((await q2.listOpenPrs()).length, 1);
});

test("#793: a locally settled dossier cannot be confirmed open by its old stamp", async () => {
  const old = dossierRow("approved", {candidate: false, gh_pr_state: "open",
    payload: {last_synced_at: "2026-12-19T09:05:00Z", pr_title: "Dossier"}});
  const q = loadQueries(fakeSql({engineerRows: [], dossierRows: [old]}));
  assert.equal((await q.listOpenPrs()).length, 0);
  assert.equal((await q.headlineCounters()).open_prs, 0);
});

test("#793 actual SQL: two tenants, duplicate URLs, dossier sync and terminal observations", async (t) => {
  let PGlite;
  try { ({PGlite} = require("@electric-sql/pglite")); } catch { t.skip("PGlite unavailable"); return; }
  const db = new PGlite();
  try {
    await db.exec(`CREATE TABLE engineer_runs(tenant_id text, project text, pr_url text, completed_at timestamptz, payload jsonb, decision_id text, pr_state text);
      CREATE TABLE decisions(id text, tenant_id text, project text, type text, status text, created_at timestamptz, payload jsonb);
      CREATE TABLE tenant_projects(tenant_id text, project text, manifest_json jsonb);
      CREATE TABLE dossier_drafts(id text, tenant_id text, project text, pr_url text, generated_at timestamptz, status text, payload jsonb);
      CREATE TABLE activity_log(tenant_id text, project text, role text, ts timestamptz);`);
    await db.query("INSERT INTO tenant_projects VALUES ('tenant-a','demo','{\"source\":{\"repo\":\"acme/demo\"}}'), ('tenant-b','demo','{\"source\":{\"repo\":\"other/demo\"}}')");
    const stamp = "2026-12-19T09:05:00Z";
    const insert = async (num, state, at, tenant="tenant-a", alias="acme/demo") => db.query("INSERT INTO engineer_runs VALUES ($1,'demo',$2,$3,$4,NULL,$5)", [tenant, `https://github.com/${alias}/pull/${num}`,stamp,JSON.stringify({last_synced_at:at,merged_at:at}),state]);
    await insert(7,"open",stamp); await insert(7,"open",stamp,"tenant-a","ACME/DEMO");
    await insert(8,"open",stamp); await insert(8,"merged","2026-12-20T09:05:00Z");
    await insert(9,"open",stamp,"tenant-b","other/demo");
    await db.query("INSERT INTO dossier_drafts VALUES ('a','tenant-a','demo','https://github.com/acme/demo/pull/1',$1,'pr_open','{}'), ('b','tenant-a','demo','https://github.com/acme/demo/pull/2',$1,'pr_open',$2)",[stamp,JSON.stringify({gh_pr_state:"open",last_synced_at:stamp,pr_title:"Verified dossier"})]);
    const tag=async(strings,...vals)=>{let query=strings[0];for(let i=1;i<strings.length;i++) query+=`$${i}`+strings[i];return (await db.query(query,vals)).rows;};
    const q = loadQueries(tag);
    const rows=await q.listOpenPrs();
    assert.equal(rows.length,3);
    assert.equal(rows.filter(r=>r.syncConfirmed).length,2);
    assert.equal(rows.find(r=>r.prNumber===2).title,"Verified dossier");
    assert.equal(rows.find(r=>r.prNumber===1).syncConfirmed,false);
    assert.equal((await q.headlineCounters()).open_prs,2);
    // A local owner merge/decline can settle a draft before the next
    // reconciliation. The old open stamp is no longer current evidence.
    for (const settled of ["merged", "kept", "rejected"]) {
      await db.query("UPDATE dossier_drafts SET status=$1 WHERE id='b'", [settled]);
      assert.equal((await q.listOpenPrs()).some(r=>r.prNumber===2), false, settled);
      assert.equal((await q.headlineCounters()).open_prs, 1, settled);
    }
    // A subsequent confirmed external reopen is again eligible.
    await db.exec("UPDATE dossier_drafts SET status='pr_open' WHERE id='b'");
    assert.equal((await q.headlineCounters()).open_prs, 2);
  } finally { await db.close(); }
});

test("#793 actual Postgres metadata update preserves lifecycle and refuses stale observations", async (t) => {
  let PGlite;
  try { ({PGlite} = require("@electric-sql/pglite")); } catch { t.skip("PGlite unavailable"); return; }
  const db = new PGlite();
  try {
    await db.exec("CREATE TABLE dossier_drafts (id text, project text, status text, pr_url text, pr_number int, payload jsonb)");
    const url="https://github.com/acme/demo/pull/2";
    await db.query("INSERT INTO dossier_drafts VALUES ('d','demo','pr_open',$1,2,'{\"status\":\"pr_open\",\"markdown\":\"preserve me\"}')",[url]);
    const source=fs.readFileSync(path.join(__dirname,"..","..","src/minions/dossiers/store_postgres.py"),"utf8");
    const sql=source.match(/UPDATE dossier_drafts SET payload = payload \|\| %s[\s\S]*?::timestamptz <= %s\)/)[0];
    let i=0;const query=sql.replace(/%s/g,()=>`$${++i}`);
    const write=at=>db.query(query,[JSON.stringify({gh_pr_state:"open",last_synced_at:at,pr_title:"Dossier"}),"d","demo",url,2,at]);
    await write("2026-12-20T10:00:00Z");
    await write("2026-12-19T10:00:00Z");
    let row=(await db.query("SELECT * FROM dossier_drafts")).rows[0];
    assert.equal(row.payload.last_synced_at,"2026-12-20T10:00:00Z");
    assert.equal(row.payload.markdown,"preserve me");
    await db.exec("UPDATE dossier_drafts SET status='rejected', payload=payload||'{\"status\":\"rejected\"}'");
    await write("2026-12-21T10:00:00Z");
    row=(await db.query("SELECT * FROM dossier_drafts")).rows[0];
    assert.equal(row.status,"rejected");
    assert.equal(row.payload.status,"rejected");
    assert.equal(row.payload.last_synced_at,"2026-12-20T10:00:00Z");
  } finally {await db.close();}
});

test("#811 actual SQL: confirmed-open, recorded approval and fresh evidence are different dimensions", async (t) => {
  let PGlite;
  try { ({PGlite} = require("@electric-sql/pglite")); } catch { t.skip("PGlite unavailable"); return; }
  const db = new PGlite();
  try {
    await db.exec(`CREATE TABLE engineer_runs(tenant_id text, project text, pr_url text, completed_at timestamptz, payload jsonb, decision_id text, pr_state text);
      CREATE TABLE decisions(id text, tenant_id text, project text, type text, status text, created_at timestamptz, payload jsonb);
      CREATE TABLE tenant_projects(tenant_id text, project text, manifest_json jsonb);
      CREATE TABLE dossier_drafts(id text, tenant_id text, project text, pr_url text, generated_at timestamptz, status text, payload jsonb);
      CREATE TABLE activity_log(tenant_id text, project text, role text, ts timestamptz);`);
    await db.query("INSERT INTO tenant_projects VALUES ('tenant-a','demo',$1), ('tenant-b','demo',$2)", [JSON.stringify({source:{repo:"acme/demo"}}), JSON.stringify({source:{repo:"other/demo"}})]);
    const stamp = new Date(Date.now() - 60_000).toISOString();
    const staleStamp = new Date(Date.now() - 12 * 3_600_000).toISOString();
    const head = "a".repeat(40);
    const evidence = {last_synced_at: stamp, ci_last_checked_at: stamp, review_status: "crew_approved",
      gh_head_sha: head, reviewed_head_sha: head, ci_conclusion: "success", gh_check_conclusion: "success", gh_review_state:"approved"};
    const insert = async (num, overrides={}, state="open", tenant="tenant-a", repo="acme/demo") =>
      db.query("INSERT INTO engineer_runs VALUES ($1,'demo',$2,$3,$4,NULL,$5)",
        [tenant, `https://github.com/${repo}/pull/${num}`, stamp, JSON.stringify({...evidence,...overrides}), state]);
    await insert(1); await insert(1, {}, "open", "tenant-a", "ACME/DEMO");
    await insert(2, {reviewed_head_sha: "b".repeat(40)});
    await insert(3, {last_synced_at: staleStamp});
    await insert(4, {sync_error: "read failed"});
    for (let n=5;n<=8;n++) await insert(n, {review_status:"reviewing"});
    await insert(9); await insert(9, {last_synced_at: new Date(Date.now()-30_000).toISOString()}, "closed");
    await insert(10, {last_synced_at: null});
    await insert(11, {}, "open", "tenant-b", "other/demo");
    await insert(12, {}, "open", "tenant-a", "wrong/demo");
    const tag=async(strings,...vals)=>{let query=strings[0];for(let i=1;i<strings.length;i++) query+=`$${i}`+strings[i];return (await db.query(query,vals)).rows;};
    const q=loadQueries(tag);
    const prs=await q.listOpenPrs();
    assert.deepEqual(JSON.parse(JSON.stringify(q.openPrSummary(prs))),
      {confirmedOpen:8,unconfirmed:2,crewApproved:4,freshEvidence:1});
    assert.equal((await q.headlineCounters(prs)).open_prs,8);
    assert.equal(q.openPrApprovalLine(prs),"4 crew-approved PRs (recorded) · 1 with a matching reviewed head and recent recorded green checks");
    assert.equal(prs.filter(r=>r.freshReviewEvidence).map(r=>r.prNumber).join(","),"1");
    // Missing CI, future timestamp, unknown SHA, or changes requested must
    // not count as fresh evidence even if the crew status is still approved.
    for (const patch of [{gh_check_conclusion:null},{ci_last_checked_at:null},{ci_last_checked_at:staleStamp},
      {ci_last_checked_at:new Date(Date.now()+60_000).toISOString()},{reviewed_head_sha:null},{gh_review_state:null},{gh_review_state:"changes_requested"}]) {
      await db.query("UPDATE engineer_runs SET payload=$1 WHERE tenant_id='tenant-a' AND lower(pr_url)='https://github.com/acme/demo/pull/1'",[JSON.stringify({...evidence,...patch})]);
      assert.equal(q.openPrSummary(await q.listOpenPrs()).freshEvidence,0,JSON.stringify(patch));
    }
  } finally { await db.close(); }
});
