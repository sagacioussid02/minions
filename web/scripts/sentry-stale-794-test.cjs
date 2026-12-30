process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// #794: Sentry freshness. A pass is "verified" only while its sample is
// fresh — older than two probe cadences (20 min) it is stale: not counted
// as verified anywhere, and every surface says so instead of letting the
// freshest probe (or a days-old "Last OK") speak for current health.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, URL, console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sentry = load("lib/sentry.ts");
const BOUND = sentry.SITE_HEALTH_STALE_AFTER_MS;
const NOW = new Date("2026-12-29T22:00:00Z");
const at = (msAgo) => new Date(NOW.getTime() - msAgo).toISOString();

test("the staleness bound is two probe cadences: 20 minutes", () => {
  assert.equal(sentry.SENTRY_PROBE_INTERVAL_MS, 10 * 60 * 1000);
  assert.equal(BOUND, 20 * 60 * 1000);
});

test("a fresh pass is verified; a pass older than the bound is stale", () => {
  assert.equal(sentry.siteHealthCheckState(true, at(2 * 60 * 1000), NOW), "verified");
  assert.equal(sentry.siteHealthCheckState(true, at(BOUND - 1000), NOW), "verified");
  // Exactly at the bound is not older than it.
  assert.equal(sentry.siteHealthCheckState(true, at(BOUND), NOW), "verified");
  assert.equal(sentry.siteHealthCheckState(true, at(BOUND + 1000), NOW), "stale");
  assert.equal(sentry.siteHealthCheckState(true, at(4 * 24 * 3600 * 1000), NOW), "stale");
});

test("a failure is failing at any age — staleness never softens it", () => {
  assert.equal(sentry.siteHealthCheckState(false, at(60 * 1000), NOW), "failing");
  assert.equal(sentry.siteHealthCheckState(false, at(4 * 24 * 3600 * 1000), NOW), "failing");
});

function check(over = {}) {
  return {
    check_path: "/", name: null, state: "verified", ok: true, status_code: 200,
    latency_ms: 120, error: null,
    last_check_at: "2026-12-29T21:58:00Z", last_ok_at: "2026-12-29T21:58:00Z", last_failed_at: null,
    p50_ms_24h: 110, p99_ms_24h: 300, uptime_24h: 1, samples_24h: 12, incident: null, ...over,
  };
}
function project(over = {}, checks = [check()]) {
  return {
    project: "demo-site", ok: checks.every((c) => c.ok), checks,
    cert_expires_at: null, cert_days_until: null, cert_severity: null, ...over,
  };
}
const health = (...projects) => ({ projects, renewals: [] });
const staleCheck = (over = {}) =>
  check({ state: "stale", last_check_at: "2026-12-25T21:58:00Z", last_ok_at: "2026-12-25T21:58:00Z", ...over });

test("checkCounts accounts a stale check separately — never as verified", () => {
  const p = project({}, [
    check(),
    staleCheck({ check_path: "/api" }),
    check({ check_path: "/down", state: "failing", ok: false, status_code: 500, error: "HTTP 500" }),
    check({ check_path: "/never", state: "unverified", ok: false, status_code: null, latency_ms: null, last_ok_at: null }),
  ]);
  assert.deepEqual(
    { ...sentry.checkCounts(p) },
    { verified: 1, failing: 1, unverified: 1, stale: 1, total: 4 },
  );
});

test("siteCounts: a stale-only project is waiting, never green", () => {
  assert.deepEqual(
    { ...sentry.siteCounts(health(project({}, [staleCheck()])), []) },
    { green: 0, total: 1, waiting: 1 },
  );
  assert.deepEqual(
    { ...sentry.siteCounts(health(project()), []) },
    { green: 1, total: 1, waiting: 0 },
  );
});

test("the Home tile does not call a stale-only project up", () => {
  const tile = sentry.siteTile(health(project({}, [staleCheck()])), [], NOW);
  assert.equal(tile.tone, "attention");
  assert.equal(tile.text, "demo-site: 0 of 1 checks verified");
  assert.match(tile.detail, /not run recently/);
});

// --- Rendering: the Sentry panel names the stale state and the age. ---

const panel = load("components/sentry/SiteHealthPanel.tsx", {
  "@/lib/sentry": sentry,
  "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData }) },
});

test("the panel renders a stale pill with its age, a Last checked column, and a stale count", () => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const initial = health(
    project({}, [
      check(),
      staleCheck({ check_path: "/api", last_check_at: old, last_ok_at: old }),
    ]),
  );
  const html = renderToStaticMarkup(React.createElement(panel.SiteHealthPanel, { initial }));
  assert.match(html, /Last checked/);
  assert.match(html, /stale · 3d ago/);
  assert.match(html, /1 of 2 verified/);
  assert.match(html, /· 1 stale/);
});

test("the panel renders no stale pill when every check is fresh", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.SiteHealthPanel, { initial: health(project()) }),
  );
  assert.match(html, /Last checked/);
  assert.doesNotMatch(html, /stale ·/);
  assert.doesNotMatch(html, /· \d+ stale/);
});

// --- Rendering: the sidebar footer names the oldest check once stale. ---

const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
const sidebar = load("components/sidebar/Sidebar.tsx", {
  "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
  "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData, isError: false }) },
  "next/link": { __esModule: true, default: Link },
  "@/lib/sentry": sentry,
  "@/lib/roles": { prettyRole: (r) => r },
  "@/lib/cost-gauge": { costGaugeState: () => "has_data" },
  "@/lib/unattributed": load("lib/unattributed.ts"),
  "@/lib/cost-client": { costQueryKey: (s) => ["cost", s], costScope: () => "unscoped", fetchCostFor: async () => ({}) },
  "@/components/crew/GuidancePanel": { GuidancePanel: () => null },
});

test("the sidebar footer names the oldest check's age once it is stale", () => {
  const fresh = new Date(Date.now() - 2 * 60 * 1000).toISOString();
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const initial = {
    ...health(
      project({}, [
        check({ last_check_at: fresh, last_ok_at: fresh }),
        staleCheck({ check_path: "/api", last_check_at: old, last_ok_at: old }),
      ]),
    ),
    targets: [],
  };
  const html = renderToStaticMarkup(React.createElement(sidebar.SentryTile, { initial }));
  assert.match(html, /oldest check 3 d ago — stale/);
});

test("the sidebar footer stays plain when every sampled check is fresh", () => {
  const fresh = new Date(Date.now() - 2 * 60 * 1000).toISOString();
  const initial = {
    ...health(project({}, [check({ last_check_at: fresh, last_ok_at: fresh })])),
    targets: [],
  };
  const html = renderToStaticMarkup(React.createElement(sidebar.SentryTile, { initial }));
  assert.match(html, /1 of 1 verified/);
  assert.doesNotMatch(html, /stale/);
});
