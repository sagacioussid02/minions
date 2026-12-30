/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #169: HQ counted and linked every engineer_runs.pr_url as a real PR.
// A reference on a different repo than the project's manifest repo (or one
// flagged at save time) is now listed as Unverified and not counted.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const { renderToStaticMarkup } = require("react-dom/server");

const TID = "00000000-0000-0000-0000-000000000001";

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    console,
    require: (name) => (name in imports ? imports[name] : name.startsWith("react") ? require(name) : stub),
  });
  return mod;
}

const pv = load("lib/pr-verification.ts");
const REPO = "acme-labs/demo-site";

test("a PR on the project's repo is verified; owner/repo match ignores case", () => {
  assert.equal(pv.verifyPrUrl("https://github.com/acme-labs/demo-site/pull/5", REPO).verified, true);
  assert.equal(pv.verifyPrUrl("https://github.com/Acme-Labs/Demo-Site/pull/5/files", REPO).verified, true);
});

test("a PR on another repo is unverified and names both repos", () => {
  const v = pv.verifyPrUrl("https://github.com/acme-labs/hello-site/pull/5", REPO);
  assert.equal(v.verified, false);
  assert.equal(v.reason, "points at acme-labs/hello-site, not this project's repo acme-labs/demo-site");
});

test("text that is not a GitHub PR URL is unverified", () => {
  for (const url of ["PR #5", "https://example.com/acme-labs/demo-site/pull/5", "https://github.com/acme-labs/demo-site/issues/5"]) {
    assert.equal(pv.verifyPrUrl(url, REPO).verified, false, url);
  }
});

test("a repo-name lookalike does not pass ('_' is not a wildcard)", () => {
  assert.equal(pv.verifyPrUrl("https://github.com/acme-labs/demoXsite/pull/5", "acme-labs/demo_site").verified, false);
});

test("with no known repo the reference stays trusted, but a save-time flag always wins", () => {
  assert.equal(pv.verifyPrUrl("https://github.com/x/y/pull/1", null).verified, true);
  const flagged = pv.verifyPrUrl("https://github.com/x/y/pull/1", null, "pr_url points at x/y, not the project's repo a/b");
  assert.equal(flagged.verified, false);
  assert.match(flagged.reason, /points at x\/y/);
});

// ---- the counter and the list, through the real queries ----------------------------

function openRun(project, prUrl, payload = {}) {
  // A real open PR run carries pr_sync's confirmation stamp (PR 5 task 1).
  return { project, kind: "implementation", pr_state: "open", candidate: true, pr_url: prUrl, completed_at: new Date("2026-12-10T12:00:00Z"), payload: { last_synced_at: "2026-12-10T12:05:00Z", ...payload }, decision_summary: "Sprint 1", project_repo: project === "demo-site" ? REPO : null };
}

function queriesWith(rows) {
  const seen = [];
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    seen.push({ text, values });
    if (/FROM engineer_runs er/.test(text) && /pr_state = 'open'/.test(text)) return rows;
    if (/AS open_prs/.test(text)) {
      return [{ open_prs: values[0], pending_approvals: 0, agents_active_5min: 0, queued_fixes: 0, merged_at: [] }];
    }
    return [];
  };
  const q = load("lib/queries.ts", {
    "./db": { sql: () => db },
    "./tenant": { getTenantId: async () => TID, getCurrentTenant: async () => ({ tenant_id: TID }) },
    "./incident-brief": load("lib/incident-brief.ts", { "./error-presentation": load("lib/error-presentation.ts"), "./time-format": load("lib/time-format.ts") }), "./pr-verification": pv,
  });
  return { q, seen };
}

const ROWS = [
  openRun("demo-site", "https://github.com/acme-labs/demo-site/pull/7"),
  openRun("demo-site", "https://github.com/acme-labs/hello-site/pull/5"),
  openRun("demo-site", "https://github.com/acme-labs/demo-site/pull/8", { pr_url_unverified: "pr_url points at acme-labs/x, not the project's repo acme-labs/demo-site" }),
  openRun("local-tool", "https://github.com/someone/local-tool/pull/2"),
];

test("the Open PRs counter counts only references that resolve to the project's repo", async () => {
  const { q, seen } = queriesWith(ROWS);
  const counters = await q.headlineCounters();
  assert.equal(counters.open_prs, 1, "only #7 on demo-site has verified repo and sync proof");
  const rowsSql = seen.find((x) => /FROM engineer_runs er/.test(x.text)).text;
  assert.match(rowsSql, /manifest_json->'source'->>'repo'/);
  assert.match(rowsSql, /t\.tenant_id = \?/, "the repo lookup stays inside the tenant");
});

test("the list marks unverified references with why", async () => {
  const { q } = queriesWith(ROWS);
  const prs = await q.listOpenPrs();
  assert.equal(prs.length, 4, "unverified references are listed, not hidden");
  assert.equal(prs[0].unverifiedReason, null);
  assert.equal(prs[1].unverifiedReason, "points at acme-labs/hello-site, not this project's repo acme-labs/demo-site");
  assert.match(prs[2].unverifiedReason, /^pr_url points at acme-labs\/x/);
  assert.match(prs[3].unverifiedReason, /no verified project repository/);
});

test("the Open PRs page counts verified PRs and never links an unverified one", async () => {
  const { q } = queriesWith(ROWS);
  const prs = await q.listOpenPrs();
  const page = load("app/hq/prs/page.tsx", { "@/lib/queries": { ...q, listOpenPrs: async () => prs } });
  const html = renderToStaticMarkup(await page.default());
  assert.match(html, /Open PRs \(<!-- -->1<!-- -->\)|Open PRs \(1\)/);
  assert.match(html, /3 more references are not confirmed open and not counted\./);
  assert.equal((html.match(/data-pr-verified="false"/g) ?? []).length, 3);
  assert.match(html, /Unverified/);
  assert.doesNotMatch(html, /href="https:\/\/github\.com\/acme-labs\/hello-site\/pull\/5"/);
  assert.match(html, /href="https:\/\/github\.com\/acme-labs\/demo-site\/pull\/7"/);
});

test("#811: the PR page uses the shared recorded crew-approved tally, without claiming merge entitlement", async () => {
  const stamp = new Date(Date.now() - 60_000).toISOString();
  const head = "a".repeat(40);
  const evidence = {
    review_status: "crew_approved", last_synced_at: stamp,
    reviewed_head_sha: head, gh_head_sha: head, gh_check_conclusion: "success",
    ci_conclusion: "success", ci_last_checked_at: stamp, gh_review_state: "approved",
  };
  const { q } = queriesWith([
    openRun("demo-site", `https://github.com/${REPO}/pull/20`, evidence),
    openRun("demo-site", `https://github.com/${REPO}/pull/21`, {...evidence, reviewed_head_sha: "b".repeat(40)}),
  ]);
  const prs = await q.listOpenPrs();
  const page = load("app/hq/prs/page.tsx", {"@/lib/queries": {...q, listOpenPrs: async () => prs}});
  const html = renderToStaticMarkup(await page.default());
  assert.match(html, /2 crew-approved PRs \(recorded\) · 1 with a matching reviewed head and recent recorded green checks/);
  assert.match(html, /Current readiness unconfirmed/);
  assert.match(html, /Recheck GitHub before merging/);
  assert.doesNotMatch(html, /ready for you to merge/);
});
