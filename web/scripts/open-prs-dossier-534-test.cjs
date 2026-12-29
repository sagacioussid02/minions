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
    "./meetings/rituals": {},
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
    if (text.includes("FROM dossier_drafts")) return dossierRows;
    if (text.includes("FROM engineer_runs")) return engineerRows;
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
  decision_id: null,
  decision_status: null,
  dossier_blocked: null,
};

const dossierRow = (decisionStatus, overrides = {}) => ({
  project: "demo",
  pr_url: "https://github.com/acme/demo/pull/3",
  completed_at: new Date("2026-12-19T09:00:00Z"),
  payload: null,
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

test("#534: the Home counter counts the dossier PR — counter and list agree", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [engineerRow], dossierRows: [dossierRow("pending")] }));
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 2);
});

test("#534: a tenant whose only open PR is the dossier PR counts one, not zero", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("pending")] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs.length, 1);
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#534: after the owner approves, the row shows approved and stays counted", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("approved")] }));
  const prs = await queries.listOpenPrs();
  assert.equal(prs[0].approvalState, "approved");
  const counters = await queries.headlineCounters();
  assert.equal(counters.open_prs, 1);
});

test("#534: after the owner declines, the row shows declined and stays counted until GitHub closes it", async () => {
  const queries = loadQueries(fakeSql({ engineerRows: [], dossierRows: [dossierRow("rejected")] }));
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
