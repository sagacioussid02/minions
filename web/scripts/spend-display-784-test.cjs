/* eslint-disable @typescript-eslint/no-require-imports */
// #784 (Dot r2): every spend surface renders a shared display name as an
// aggregate with no single-project limit or "spent" claim, and one raw
// amount always reads the same through one signed cents policy. These
// tests render the actual components (SSR) and the actual project page
// loader over real SQL in PGlite.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const WEB = path.join(__dirname, "..");

function load(rel, imports = {}) {
  const source = fs.readFileSync(path.join(WEB, rel), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, module: { exports }, process, Number, Map, Set, Date, JSON, Math, Error, Promise, URL, Object, Array, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const T = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";

const unattributed = load("lib/unattributed.ts");
const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
const common = {
  "next/link": { __esModule: true, default: Link },
  "@/components/time/LocalTime": { LocalTime: ({ iso }) => iso },
  "@/lib/run-view": { stateLabel: (s) => s },
  "@/lib/unattributed": unattributed,
};
const groupSection = load("components/spend/GroupSection.tsx", common);
const sidebar = load("components/sidebar/Sidebar.tsx", {
  ...common,
  "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData, isError: false }) },
  "@/lib/sentry": { siteCounts: () => ({}), siteTile: () => ({}) },
  "@/lib/cost-gauge": { costGaugeState: () => "has_data" },
  "@/lib/cost-client": { costQueryKey: (s) => ["cost", s], costScope: () => "unscoped", fetchCostFor: async () => ({}) },
  "@/components/crew/GuidancePanel": { GuidancePanel: () => null },
});
const wc = load("lib/what-changed.ts");
const text = (el) => renderToStaticMarkup(el).replace(/<[^>]+>/g, "").replace(/&#x27;/g, "'")
  .replace(/&amp;/g, "&").replace(/\s+/g, " ");

const summary = (lines, unattributedUsd = 0) => ({ sandbox_limits: lines, unattributed_usd: unattributedUsd });
const group = (over) => ({ project: "demo", total_usd: 0, unattributed_usd: 0, runs: [], ...over });

test("a shared name states the aggregate and never one project's limit (SSR)", () => {
  const shared = { project: "demo", limit_usd: null, shared_projects: 2, recorded_spend_usd: 7 };
  const side = text(React.createElement(sidebar.SandboxLimits, { summary: summary([shared]) }));
  assert.match(side, /demo: \$7\.00 recorded, shared by 2 projects, so this aggregate can't be compared with any one project's limit; each project's own limit still applies\./);
  assert.doesNotMatch(side, /lifetime sandbox limit/);
  const sec = text(React.createElement(groupSection.GroupSection, { group: group({ total_usd: 7 }), limit: shared }));
  assert.match(sec, /\$7\.00 recorded, shared by 2 projects, so this aggregate can't be compared/);
  assert.doesNotMatch(sec, /lifetime sandbox limit/);
  // A unique name keeps its limit.
  const solo = { project: "solo", limit_usd: 10, shared_projects: 1, recorded_spend_usd: 2 };
  assert.match(text(React.createElement(sidebar.SandboxLimits, { summary: summary([solo]) })),
    /solo: \$2\.00 recorded of \$10\.00 lifetime sandbox limit\./);
  // An impossible line (count above 1 WITH a limit) still shows the
  // ambiguity, never the false cap; an unknown count is not guessed.
  const bad = { project: "demo", limit_usd: 5, shared_projects: 2, recorded_spend_usd: 7 };
  assert.doesNotMatch(text(React.createElement(sidebar.SandboxLimits, { summary: summary([bad]) })), /\$5\.00/);
  const unknown = { project: "demo", limit_usd: null, recorded_spend_usd: 7 };
  const u = text(React.createElement(sidebar.SandboxLimits, { summary: summary([unknown]) }));
  assert.match(u, /shared by more than one project/);
  assert.doesNotMatch(u, /shared by 2/);
});

test("the schema refuses a shared name with a limit and a missing limit with no reason", () => {
  const { CostSummarySchema } = load("lib/schemas.ts", { zod: require("zod") });
  const line = CostSummarySchema.shape.sandbox_limits.element;
  const ok = (l) => line.safeParse(l).success;
  assert.equal(ok({ project: "d", limit_usd: null, shared_projects: 2, recorded_spend_usd: 7 }), true);
  assert.equal(ok({ project: "d", limit_usd: 5, shared_projects: 1, recorded_spend_usd: 7 }), true);
  assert.equal(ok({ project: "d", limit_usd: 5, recorded_spend_usd: 7 }), true); // legacy shape
  assert.equal(ok({ project: "d", limit_usd: 5, shared_projects: 2, recorded_spend_usd: 7 }), false);
  assert.equal(ok({ project: "d", limit_usd: null, recorded_spend_usd: 7 }), false);
  assert.equal(ok({ project: "d", limit_usd: null, shared_projects: 1, recorded_spend_usd: 7 }), false);
});

test("one raw amount reads the same in header, line and project numbers (SSR, Dot r2)", () => {
  for (const [raw, shown] of [[-0.015, "-$0.02"], [0.015, "$0.02"], [-2.675, "-$2.68"], [2.675, "$2.68"],
    [-0.005, "-$0.01"], [0.004, "$0.00"], [-0.004, "$0.00"]]) {
    assert.equal(unattributed.usd(raw), shown, `usd(${raw})`);
    assert.equal(wc.usd(raw), shown, `mirror usd(${raw})`);
    const sec = text(React.createElement(groupSection.GroupSection, {
      group: group({ project: null, total_usd: raw, unattributed_usd: raw }), limit: undefined,
    }));
    assert.ok(sec.includes(`${shown} recorded`), `header for ${raw}: ${sec}`);
    if (unattributed.hasUnattributed(raw)) assert.ok(sec.includes(`No run recorded${raw < 0 ? " corrections" : ""}${shown}`), `line for ${raw}: ${sec}`);
    const line = wc.numbersLine({ sprints_proposed: 0, sprints_approved: 0, sprints_held: 0, prs_merged: 0,
      questions: 0, spend_usd: raw, unattributed_usd: raw });
    assert.ok(line.includes(`${shown} spent`), `numbers line for ${raw}: ${line}`);
    if (unattributed.hasUnattributed(raw)) assert.ok(line.includes(`(${shown} with no run recorded`), line);
  }
  // A shown -$0.00 never appears.
  assert.equal(unattributed.usd(-0.001), "$0.00");
  // Sidebar headline amounts use the same helper.
  const src = fs.readFileSync(path.join(WEB, "components/sidebar/Sidebar.tsx"), "utf8");
  assert.doesNotMatch(src, /_usd\.toFixed\(2\)/);
});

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
    CREATE TABLE tenant_projects (tenant_id uuid, project text, manifest_json jsonb, current_generation int);
    CREATE TABLE decisions (tenant_id uuid, project text, sprint_number int, status text, payload jsonb);
    CREATE TABLE questions (tenant_id uuid, project text);
  `);
  const tagged = async (strings, ...vals) => {
    let q = strings[0];
    for (let i = 1; i < strings.length; i++) q += `$${i}` + strings[i];
    return (await db.query(q, vals.map((v) => (v instanceof Date ? v.toISOString() : v)))).rows;
  };
  return { db, tagged };
}

test("the project page for each same-name slug says shared, never its own spend (real SQL, Dot r2)", async (t) => {
  const h = await pglite(t);
  if (!h) return;
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\",\"sandbox_budget_usd\":5}', 1)", [T]);
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'paid-other', '{\"name\":\"demo\"}', 1)", [T]);
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'solo', '{\"name\":\"solo\"}', 1)", [T]);
  await h.db.query("INSERT INTO tenant_projects VALUES ($1, 'demo', '{\"name\":\"demo\"}', 1)", [OTHER]);
  for (const [tenant, project, usd] of [[T, "demo", 3], [T, "demo", 4], [T, "solo", 2], [OTHER, "demo", 99]]) {
    await h.db.query("INSERT INTO cost_log (ts, tenant_id, project, cost_usd, payload) VALUES ('2026-12-29T10:00:00Z', $1, $2, $3, '{}')",
      [tenant, project, usd]);
  }
  const db = { sql: () => h.tagged };
  const runs = load("lib/runs.ts", { "./db": db });
  const page = load("lib/project-page.ts", { "@/lib/db": db, "@/lib/runs": runs });
  for (const slug of ["demo", "paid-other"]) {
    const data = await page.loadProjectPage(T, { slug, name: "demo" });
    assert.equal(data.numbers.shared_projects, 2);
    const line = wc.numbersLine(data.numbers);
    assert.match(line, /\$7\.00 recorded under the shared name demo \(2 projects; this project's own spend is unverified\)/);
    assert.doesNotMatch(line, /spent/);
  }
  const solo = await page.loadProjectPage(T, { slug: "solo", name: "solo" });
  assert.equal(solo.numbers.shared_projects, 1);
  assert.match(wc.numbersLine(solo.numbers), /\$2\.00 spent/);
  await h.db.close();
});

test("#790 founder Home distinguishes projectless, named and no-run spend (SSR)", () => {
  const html = text(React.createElement(sidebar.SandboxLimits, {summary: {
    sandbox_limits: [], unattributed_usd: 1.75, other_project_usd: 9,
    no_run_usd: 7.25, project_no_run_usd: 7,
  }}));
  assert.match(html, /Other named projects: \$9\.00 recorded/);
  assert.match(html, /No project recorded: \$1\.75 recorded/);
  assert.match(html, /Of the above, no run recorded: \$7\.25/);
  assert.doesNotMatch(html, /Unattributed/);
});
