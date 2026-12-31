/* eslint-disable @typescript-eslint/no-require-imports */
// #534 r2 (Dot's HOLD): the decision detail's dossier observation must be
// bound to the exact ask — same tenant, same project, same canonical PR
// URL/number, verified against the project's manifest repo — and read
// honestly: an observation on a locally settled draft is historical, and
// a state with no usable observation stamp is unconfirmed, never "last
// confirmed". These fixtures render the real DecisionPage against PGlite
// running the page's real SQL.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function loadModule(file, imports = {}, jsx = false) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      ...(jsx ? { jsx: ts.JsxEmit.ReactJSX } : {}),
    },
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

const dossier = loadModule("lib/dossier.ts", { "./db": { sql: () => async () => [] } });

test("dossierPrStateLabel: no usable stamp is unconfirmed, never 'last confirmed' (#534 r2)", () => {
  const now = Date.parse("2026-12-31T12:00:00Z");
  for (const stamp of [null, undefined, "", "not-a-date", "2026-12-31T13:00:00Z"]) {
    const label = dossier.dossierPrStateLabel("open", stamp, now);
    assert.match(label, /Not confirmed on GitHub yet/, JSON.stringify(stamp));
    assert.doesNotMatch(label, /last confirmed/, JSON.stringify(stamp));
  }
  // A terminal state without a stamp is likewise unproven.
  assert.match(dossier.dossierPrStateLabel("merged", null, now), /Not confirmed on GitHub yet/);
  assert.match(dossier.dossierPrStateLabel("merged", "2026-12-31T11:00:00Z", now), /was merged/);
});

test("dossierPrStateLabel: an open observation on a settled draft is historical (#534 r2)", () => {
  const now = Date.parse("2026-12-31T12:00:00Z");
  const fresh = "2026-12-31T11:30:00Z";
  for (const settled of ["merged", "kept", "rejected", "superseded"]) {
    const label = dossier.dossierPrStateLabel("open", fresh, now, settled);
    assert.match(label, /historical/, settled);
    assert.doesNotMatch(label, /GitHub confirms this pull request is open/, settled);
  }
  assert.equal(
    dossier.dossierPrStateLabel("open", fresh, now, "pr_open"),
    "GitHub confirms this pull request is open.",
  );
  assert.equal(
    dossier.dossierPrStateLabel("open", fresh, now),
    "GitHub confirms this pull request is open.",
  );
});

// ---------- the real page, real SQL ----------

const TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
const OTHER_TENANT = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
const DECISION_ID = "11111111-1111-1111-1111-111111111111";
const DRAFT_ID = "22222222-2222-2222-2222-222222222222";
const PR_URL = "https://github.com/acme/demo/pull/7";

function Link(p) {
  return React.createElement("a", { href: p.href, className: p.className }, p.children);
}
function LocalTime(p) {
  return React.createElement("time", null, p.iso);
}

async function makeDb(t) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite unavailable");
    return null;
  }
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE decisions(id uuid, tenant_id uuid, project text, status text, type text,
      risk text, sprint_number int, created_at timestamptz, structured_plan jsonb, payload jsonb);
    CREATE TABLE dossier_drafts(id uuid, tenant_id uuid, project text, status text,
      pr_url text, pr_number int, generated_at timestamptz, payload jsonb);
    CREATE TABLE tenant_projects(tenant_id uuid, project text, manifest_json jsonb);
    CREATE TABLE tasks(tenant_id uuid, decision_id uuid, title text, status text,
      pr_url text, created_at timestamptz);
    CREATE TABLE engineer_runs(tenant_id uuid, decision_id text, pr_url text, payload jsonb);
  `);
  const tag = async (strings, ...vals) => {
    let q = strings[0];
    for (let i = 1; i < strings.length; i++) q += `$${i}` + strings[i];
    return (await db.query(q, vals)).rows;
  };
  return { db, tag };
}

async function seed(ctx, { draft = {}, decision = {}, repo = "acme/demo", extraRepos = [] } = {}) {
  const { db } = ctx;
  await db.query("DELETE FROM decisions");
  await db.query("DELETE FROM dossier_drafts");
  await db.query("DELETE FROM tenant_projects");
  if (repo !== null) {
    await db.query("INSERT INTO tenant_projects VALUES ($1, 'demo', $2)", [
      TENANT,
      JSON.stringify({ source: { repo } }),
    ]);
  }
  for (const extra of extraRepos) {
    await db.query("INSERT INTO tenant_projects VALUES ($1, 'demo', $2)", [
      TENANT,
      JSON.stringify({ source: { repo: extra } }),
    ]);
  }
  await db.query(
    "INSERT INTO decisions VALUES ($1, $2, 'demo', 'pending', 'dossier_merge', 'low', NULL, $3, NULL, $4)",
    [
      DECISION_ID,
      TENANT,
      new Date().toISOString(),
      JSON.stringify({
        summary: "Merge the project dossier into demo",
        rationale: "ask-time text",
        pr_url: PR_URL,
        dossier_draft_id: DRAFT_ID,
        dossier_pr_number: 7,
        dossier_head_sha: "abc123",
        dossier_target_path: "PROJECT_DOSSIER.md",
        ...decision,
      }),
    ],
  );
  if (draft !== null) {
    const d = {
      tenant: TENANT,
      project: "demo",
      status: "pr_open",
      pr_url: PR_URL,
      pr_number: 7,
      payload: { gh_pr_state: "open", last_synced_at: new Date(Date.now() - 5 * 60_000).toISOString() },
      ...draft,
    };
    await db.query("INSERT INTO dossier_drafts VALUES ($1, $2, $3, $4, $5, $6, $7, $8)", [
      DRAFT_ID,
      d.tenant,
      d.project,
      d.status,
      d.pr_url,
      d.pr_number,
      new Date().toISOString(),
      JSON.stringify(d.payload),
    ]);
  }
}

async function renderDecision(ctx) {
  const page = loadModule(
    "app/hq/decisions/[id]/page.tsx",
    {
      "next/link": { __esModule: true, default: Link },
      "@/lib/db": { sql: () => ctx.tag },
      "@/components/decisions/DossierAskButtons": { DossierAskButtons: () => null },
      "@/components/time/LocalTime": { LocalTime },
      "@/lib/decisions-inbox": { planItemsOf: () => [] },
      "@/lib/dossier": dossier,
      "@/lib/pr-verification": loadModule("lib/pr-verification.ts"),
      "@/lib/launch-state": { DOSSIER_DECISION_LINE: "decision line" },
      "@/lib/tenant": { getCurrentTenant: async () => ({ tenant_id: TENANT }) },
    },
    true,
  );
  const el = await page.default({ params: Promise.resolve({ id: DECISION_ID }) });
  return renderToStaticMarkup(el);
}

test("decision page: a matched fresh observation confirms the PR open", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx);
    const html = await renderDecision(ctx);
    assert.match(html, /GitHub confirms this pull request is open\./);
    assert.match(html, /Last checked/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a draft from another project of the same tenant proves nothing", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { draft: { project: "other-project" } });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a draft for a different PR proves nothing", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, {
      draft: { pr_url: "https://github.com/acme/demo/pull/8", pr_number: 8 },
    });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a PR URL on another repo than the project's is unverified", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { repo: "acme/other" });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a settled draft's fresh open stamp renders as historical", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { draft: { status: "merged" } });
    const html = await renderDecision(ctx);
    assert.match(html, /historical/);
    assert.doesNotMatch(html, /GitHub confirms this pull request is open\./);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: an open state with no observation stamp is unconfirmed", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { draft: { payload: { gh_pr_state: "open" } } });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /last confirmed/);
    assert.doesNotMatch(html, /Last checked/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a future observation stamp is unconfirmed", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, {
      draft: {
        payload: {
          gh_pr_state: "open",
          last_synced_at: new Date(Date.now() + 3_600_000).toISOString(),
        },
      },
    });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /Last checked/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a draft belonging to another tenant proves nothing", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { draft: { tenant: OTHER_TENANT } });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

// ---------- #534 r3: provenance must be present, unique, and number-exact ----------

const prVerification = loadModule("lib/pr-verification.ts");

test("dossierObservationVerified: missing/ambiguous repo or wrong number never verifies (#534 r3)", () => {
  assert.equal(prVerification.dossierObservationVerified(PR_URL, "acme/demo", 7), true);
  // No manifest repo at all (verifyPrUrl's legacy trust must not leak in).
  assert.equal(prVerification.dossierObservationVerified(PR_URL, null, 7), false);
  assert.equal(prVerification.dossierObservationVerified(PR_URL, undefined, 7), false);
  assert.equal(prVerification.dossierObservationVerified(PR_URL, "", 7), false);
  // The URL names a different number than the owner was asked about.
  assert.equal(prVerification.dossierObservationVerified(PR_URL, "acme/demo", 8), false);
  // No pinned number, no URL, wrong repo, malformed URL.
  assert.equal(prVerification.dossierObservationVerified(PR_URL, "acme/demo", null), false);
  assert.equal(prVerification.dossierObservationVerified(null, "acme/demo", 7), false);
  assert.equal(prVerification.dossierObservationVerified(PR_URL, "acme/other", 7), false);
  assert.equal(prVerification.dossierObservationVerified("not a url", "acme/demo", 7), false);
});

test("decision page: no manifest row leaves the observation unconfirmed (#534 r3)", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { repo: null });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: two manifest rows naming different repos leave it unconfirmed (#534 r3)", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    await seed(ctx, { extraRepos: ["acme/other"] });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});

test("decision page: a URL naming another number than the pinned one is unconfirmed (#534 r3)", async (t) => {
  const ctx = await makeDb(t);
  if (!ctx) return;
  try {
    // Draft and decision both pin #8, but the PR URL is /pull/7: the
    // draft joins, the observation is fresh — and still proves nothing
    // about the PR the owner was asked about.
    await seed(ctx, { decision: { dossier_pr_number: 8 }, draft: { pr_number: 8 } });
    const html = await renderDecision(ctx);
    assert.match(html, /Not confirmed on GitHub yet/);
    assert.doesNotMatch(html, /confirms this pull request is open/);
  } finally {
    await ctx.db.close();
  }
});
