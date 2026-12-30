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
    { ...sentry.checkCounts(p, NOW) },
    { verified: 1, failing: 1, unverified: 1, stale: 1, total: 4 },
  );
});

test("siteCounts: a stale-only project is waiting, never green", () => {
  assert.deepEqual(
    { ...sentry.siteCounts(health(project({}, [staleCheck()])), [], NOW) },
    { green: 0, total: 1, waiting: 1 },
  );
  assert.deepEqual(
    { ...sentry.siteCounts(health(project()), [], NOW) },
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

const sentryTargets = load("components/sentry/SentryTargets.tsx", { "@/lib/sentry": sentry });
const panel = load("components/sentry/SiteHealthPanel.tsx", {
  "./SentryTargets": sentryTargets,
  "@/lib/sentry": sentry,
  "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData }) },
});

test("the panel renders a stale pill with its age, a Last checked column, and a stale count", () => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const fresh = new Date(Date.now() - 2 * 60 * 1000).toISOString();
  const initial = health(
    project({}, [
      check({ last_check_at: fresh, last_ok_at: fresh }),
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
  const fresh = new Date(Date.now() - 2 * 60 * 1000).toISOString();
  const html = renderToStaticMarkup(
    React.createElement(panel.SiteHealthPanel, {
      initial: health(project({}, [check({ last_check_at: fresh, last_ok_at: fresh })])),
    }),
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

// --- Re-review (Dot HOLD on 616ddd2): render-time reclassification. ---
// The server stamps state once; clients render cached payloads long
// after. Stored states are claims, not truth: every surface re-derives
// them from the timestamp against one explicit as-of.

test("an invalid, future, or missing timestamp is never verified", () => {
  assert.equal(sentry.siteHealthCheckState(true, "not-a-timestamp", NOW), "stale");
  assert.equal(sentry.siteHealthCheckState(true, "", NOW), "stale");
  assert.equal(sentry.siteHealthCheckState(true, null, NOW), "stale");
  assert.equal(sentry.siteHealthCheckState(true, undefined, NOW), "stale");
  assert.equal(sentry.siteHealthCheckState(true, at(-60 * 1000), NOW), "stale"); // 1 min in the future
  assert.equal(sentry.effectiveCheckState(check({ last_check_at: "not-a-timestamp" }), NOW), "stale");
  assert.equal(sentry.effectiveCheckState(check({ last_check_at: at(-3600 * 1000) }), NOW), "stale");
});

test("a cached API row stamped verified in 2020 reclassifies to stale everywhere", () => {
  const cached = check({
    state: "verified", ok: true,
    last_check_at: "2020-01-01T00:00:00.000Z", last_ok_at: "2020-01-01T00:00:00.000Z",
  });
  const p = project({}, [cached]);
  assert.deepEqual(
    { ...sentry.checkCounts(p, NOW) },
    { verified: 0, failing: 0, unverified: 0, stale: 1, total: 1 },
  );
  assert.deepEqual(
    { ...sentry.siteCounts(health(p), [], NOW) },
    { green: 0, total: 1, waiting: 1 },
  );
  const tile = sentry.siteTile(health(p), [], NOW);
  assert.equal(tile.tone, "attention");
  assert.equal(tile.text, "demo-site: 0 of 1 checks verified");
});

test("state-less legacy rows age from their timestamp, never from raw ok alone", () => {
  const legacy = (over) => { const c = check(over); delete c.state; return c; };
  assert.equal(sentry.effectiveCheckState(legacy({ last_check_at: at(60 * 1000) }), NOW), "verified");
  assert.equal(sentry.effectiveCheckState(legacy({ last_check_at: at(4 * 24 * 3600 * 1000) }), NOW), "stale");
  assert.equal(sentry.effectiveCheckState(legacy({ last_check_at: "garbage" }), NOW), "stale");
});

test("monitoring with no sample is unverified — distinct from stale evidence", () => {
  const noSample = {
    check_path: "/", name: null, ok: false, status_code: null, latency_ms: null, error: null,
    last_check_at: "1970-01-01T00:00:00.000Z", last_ok_at: null, last_failed_at: null,
    p50_ms_24h: 0, p99_ms_24h: 0, uptime_24h: 1, samples_24h: 0, incident: null,
  };
  assert.equal(sentry.effectiveCheckState(noSample, NOW), "unverified");
  assert.equal(sentry.effectiveCheckState({ ...noSample, state: "unverified" }, NOW), "unverified");
  const p = project({}, [noSample]);
  assert.deepEqual(
    { ...sentry.checkCounts(p, NOW) },
    { verified: 0, failing: 0, unverified: 1, stale: 0, total: 1 },
  );
  assert.deepEqual(
    { ...sentry.siteCounts(health(p), [], NOW) },
    { green: 0, total: 1, waiting: 1 },
  );
});

test("mixed fresh/stale plus an old failure: failure preserved, stale not verified", () => {
  const p = project({}, [
    check({ last_check_at: at(60 * 1000), last_ok_at: at(60 * 1000) }),
    check({ check_path: "/old-ok", last_check_at: at(2 * 3600 * 1000), last_ok_at: at(2 * 3600 * 1000) }),
    check({
      check_path: "/down", state: "failing", ok: false, status_code: 500, error: "HTTP 500",
      last_check_at: at(3 * 24 * 3600 * 1000), last_ok_at: at(4 * 24 * 3600 * 1000),
      last_failed_at: at(3 * 24 * 3600 * 1000),
    }),
  ]);
  assert.deepEqual(
    { ...sentry.checkCounts(p, NOW) },
    { verified: 1, failing: 1, unverified: 0, stale: 1, total: 3 },
  );
  assert.deepEqual(
    { ...sentry.siteCounts(health(p), [], NOW) },
    { green: 0, total: 1, waiting: 0 },
  );
  const tile = sentry.siteTile(health(p), [], NOW);
  assert.equal(tile.tone, "danger");
  assert.match(tile.detail, /\/down: HTTP 500/);
});

// --- Rendering under a failed refetch: the retained cache ages. ---

const panelStaleCache = load("components/sentry/SiteHealthPanel.tsx", {
  "./SentryTargets": sentryTargets,
  "@/lib/sentry": sentry,
  "@tanstack/react-query": {
    useQuery: ({ initialData }) => ({ data: initialData, isError: true }),
  },
});

test("the panel ages a retained verified cache on refetch failure and says it could not refresh", () => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const initial = health(project({}, [check({ last_check_at: old, last_ok_at: old })]));
  const html = renderToStaticMarkup(
    React.createElement(panelStaleCache.SiteHealthPanel, { initial }),
  );
  assert.match(html, /Couldn’t refresh site health|Couldn&#x27;t refresh site health/);
  assert.match(html, /0 of 1 verified/);
  assert.match(html, /· 1 stale/);
  assert.match(html, /stale · 3d ago/);
  assert.doesNotMatch(html, /ok · 200/);
});

const sidebarStaleCache = load("components/sidebar/Sidebar.tsx", {
  "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
  "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData, isError: true }) },
  "next/link": { __esModule: true, default: Link },
  "@/lib/sentry": sentry,
  "@/lib/roles": { prettyRole: (r) => r },
  "@/lib/cost-gauge": { costGaugeState: () => "has_data" },
  "@/lib/unattributed": load("lib/unattributed.ts"),
  "@/lib/cost-client": { costQueryKey: (s) => ["cost", s], costScope: () => "unscoped", fetchCostFor: async () => ({}) },
  "@/components/crew/GuidancePanel": { GuidancePanel: () => null },
});

test("the sidebar ages a retained verified cache on refetch failure — 0 green, stale footer", () => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const initial = {
    ...health(project({}, [check({ last_check_at: old, last_ok_at: old })])),
    targets: [],
  };
  const html = renderToStaticMarkup(React.createElement(sidebarStaleCache.SentryTile, { initial }));
  assert.match(html, /0 \/ 1/);
  assert.match(html, /0 of 1 verified/);
  assert.match(html, /oldest check 3 d ago — stale/);
  assert.match(html, /Couldn’t refresh|Couldn&#x27;t refresh/);
});

// --- HealthEvidence (Home card): the same reclassification. ---

const evidence = load("lib/evidence.ts", { "./sentry": sentry });
const healthEvidenceCard = load("components/home/HealthEvidence.tsx", {
  "@/lib/evidence": evidence,
});

test("healthCheckEvidence reclassifies a cached verified row to stale, with age and last OK apart", () => {
  const rows = evidence.healthCheckEvidence(
    health(project({}, [check({
      last_check_at: "2020-01-01T00:00:00.000Z", last_ok_at: "2020-01-01T00:00:00.000Z",
    })])),
    NOW,
  );
  assert.equal(rows[0].state, "stale");
  assert.match(rows[0].detail, /not counted as verified/);
  assert.match(rows[0].detail, /last OK/);
  assert.equal(rows[0].last_check_at, "2020-01-01T00:00:00.000Z");
  assert.equal(rows[0].last_ok_at, "2020-01-01T00:00:00.000Z");
});

test("the Home health card renders a cached verified row as stale, not verified", () => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  const html = renderToStaticMarkup(
    React.createElement(healthEvidenceCard.HealthEvidence, {
      siteHealth: health(project({}, [check({ last_check_at: old, last_ok_at: old })])),
    }),
  );
  assert.match(html, /0 of 1 checks verified/);
  assert.match(html, /Stale/);
  assert.doesNotMatch(html, /Verified · 200/);
});
