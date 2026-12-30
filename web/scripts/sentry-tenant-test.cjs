process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #262, D6: the tenant's site in HQ, worst state first.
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
const NOW = new Date("2026-12-09T22:00:00Z");
const PAGES = "https://acme-labs.github.io/demo-site/";

function check(over = {}) {
  return {
    check_path: "/", ok: true, status_code: 200, latency_ms: 120, error: null,
    last_check_at: "2026-12-09T21:58:00Z", last_ok_at: "2026-12-09T21:58:00Z", last_failed_at: null,
    p50_ms_24h: 110, p99_ms_24h: 300, uptime_24h: 1, samples_24h: 12, ...over,
  };
}
function project(over = {}, checks = [check()]) {
  return {
    project: "demo-site", ok: checks.every((c) => c.ok), checks,
    cert_expires_at: "2027-02-26T23:45:44Z", cert_days_until: 79, cert_severity: "ok", ...over,
  };
}
function target(over = {}) {
  return {
    project: "demo-site", repo: "acme-labs/demo-site", url: PAGES, source: "deployment",
    seenAt: "2026-12-09T21:17:23Z", lastOutcome: "1 checks ok", lastRunAt: "2026-12-09T21:58:00Z", ...over,
  };
}
const health = (...projects) => ({ projects, renewals: [] });

test("a site that's up shows up, with latency", () => {
  assert.deepEqual({ ...sentry.siteTile(health(project()), [target()], NOW) }, {
    tone: "muted", text: "demo-site is up", detail: "120 ms",
  });
});

test("down beats everything, naming the check and the last time it was OK", () => {
  const down = project({}, [check({ ok: false, status_code: 404, error: "expected 200, got 404", last_ok_at: "2026-12-09T21:00:00Z" })]);
  const tile = sentry.siteTile(health(down, project({ project: "other", cert_days_until: 2 })), [target()], NOW);
  assert.equal(tile.tone, "danger");
  assert.equal(tile.text, "demo-site is down");
  assert.equal(tile.detail, "/: expected 200, got 404 · last OK 1 h ago");
});

test("a certificate expiring soon comes next", () => {
  const tile = sentry.siteTile(health(project({ cert_days_until: 6 })), [target()], NOW);
  assert.equal(tile.tone, "danger");
  assert.equal(tile.text, "demo-site's certificate expires in 6 days");
  assert.equal(sentry.siteTile(health(project({ cert_days_until: 12 })), [target()], NOW).tone, "attention");
});

test("waiting on the App permission asks the owner to act", () => {
  const t = target({ url: null, source: null, lastOutcome: "no URL yet: waiting for the GitHub App's Deployments permission" });
  const tile = sentry.siteTile(health(), [t], NOW);
  assert.equal(tile.tone, "attention");
  assert.equal(tile.text, "Sentry is off");
  assert.match(tile.detail, /Deployments permission/);
});

test("no deployment yet says how to publish; nothing to watch means no tile", () => {
  const t = target({ url: null, source: null, lastOutcome: "no URL yet: no successful production deployment found" });
  assert.match(sentry.siteTile(health(), [t], NOW).detail, /GitHub Pages works/);
  assert.equal(sentry.siteTile(health(), [target({ repo: null, url: null, source: null })], NOW), null);
  assert.equal(sentry.siteTile(health(), [], NOW), null);
});

test("a typed-in URL is not treated as monitored", () => {
  assert.equal(sentry.monitoredUrl(target({ source: "manual" })), null);
  assert.equal(sentry.monitoredUrl(target()), PAGES);
});

test("targets are read for one tenant, with that tenant's latest site check", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [{ project: "demo-site", repo: "acme-labs/demo-site", url: PAGES, source: "deployment",
      seen_at: "2026-12-09T21:17:23Z", last_outcome: "1 checks ok", last_run_at: new Date("2026-12-09T21:58:00Z") }];
  };
  const [t] = await sentry.loadSentryTargets(db, "tenant-a");
  assert.equal(t.lastRunAt, "2026-12-09T21:58:00.000Z");
  const { text, values } = calls[0];
  assert.match(text, /WHERE tp\.tenant_id = \?::uuid/);
  assert.match(text, /jobs\.tenant_id = tp\.tenant_id/);
  assert.match(text, /jobs\.kind = 'site_sentry'/);
  assert.deepEqual(values, ["tenant-a"]);
});

test("the Sentry page lists the URL and its source, or what's missing", () => {
  const { SentryTargets } = load("components/sentry/SentryTargets.tsx", { "@/lib/sentry": sentry });
  const html = renderToStaticMarkup(
    React.createElement(SentryTargets, {
      now: NOW,
      targets: [
        target(),
        target({ project: "api", repo: "acme-labs/api", url: null, source: null,
          lastOutcome: "no URL yet: waiting for the GitHub App's Deployments permission" }),
      ],
    }),
  );
  assert.match(html, /href="https:\/\/acme-labs\.github\.io\/demo-site\/"/);
  assert.match(html, /from GitHub Pages deployment, 43 min ago/);
  assert.match(html, /Approve the GitHub App&#x27;s Deployments permission/);
});

// #300: the sidebar and the Home strip read one site state.
test("a deployed site with no check yet is waiting, not unconfigured and not green", () => {
  const tile = sentry.siteTile(health(), [target()], NOW);
  assert.equal(tile.text, "Waiting for the first check");
  assert.deepEqual({ ...sentry.siteCounts(health(), [target()], NOW) }, { green: 0, total: 1, waiting: 1 });
});

test("site counts: sampled sites count even without a tenant target", () => {
  assert.deepEqual({ ...sentry.siteCounts(health(project()), [target()], NOW) }, { green: 1, total: 1, waiting: 0 });
  assert.deepEqual({ ...sentry.siteCounts(health(project()), [], NOW) }, { green: 1, total: 1, waiting: 0 });
  assert.deepEqual({ ...sentry.siteCounts(health(), [], NOW) }, { green: 0, total: 0, waiting: 0 });
});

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

test("the sidebar's first paint is the server's site state, never an empty 'not configured'", () => {
  // Fresh relative to the render instant: the tile reclassifies cached
  // states at render time (#794 re-review), so a fixed old stamp would
  // now — correctly — paint stale instead of up.
  const fresh = new Date(Date.now() - 2 * 60 * 1000).toISOString();
  const html = renderToStaticMarkup(
    React.createElement(sidebar.SentryTile, {
      initial: { ...health(project({}, [check({ last_check_at: fresh, last_ok_at: fresh })])), targets: [target()] },
    }),
  );
  assert.match(html, /1 \/ 1/);
  assert.match(html, /demo-site is up/);
  assert.doesNotMatch(html, /[Nn]ot configured/);
  const source = fs.readFileSync(path.join(__dirname, "../components/sidebar/Sidebar.tsx"), "utf8");
  assert.doesNotMatch(source, /initialData:\s*\{\s*projects:\s*\[\]/);
});

// #309: the declared checks are the denominator; no sample means unverified.
test("a declared check with no sample is unverified, never invisible or green", () => {
  const h = health(project({}, [check({ name: null, state: "verified" })]));
  const merged = sentry.mergeDeclaredChecks(h, [
    {
      project: "demo-site", monitored: true,
      checks: [{ path: "/", name: null }, { path: "/api/me", name: "Guest auth" }],
    },
  ]);
  const [p] = merged.projects;
  assert.equal(p.checks.length, 2);
  const auth = p.checks.find((c) => c.check_path === "/api/me");
  assert.equal(auth.state, "unverified");
  assert.equal(auth.name, "Guest auth");
  assert.deepEqual({ ...sentry.checkCounts(p, NOW) }, { verified: 1, failing: 0, unverified: 1, stale: 0, total: 2 });
  assert.deepEqual({ ...sentry.siteCounts(merged, [target()], NOW) }, { green: 0, total: 1, waiting: 1 });
  const tile = sentry.siteTile(merged, [target()], NOW);
  assert.equal(tile.tone, "attention");
  assert.equal(tile.text, "demo-site: 1 of 2 checks verified");
});

test("a monitored project with no samples at all appears, all unverified", () => {
  const merged = sentry.mergeDeclaredChecks(health(), [
    { project: "demo-site", monitored: true, checks: [{ path: "/api/me", name: "Guest auth" }] },
  ]);
  assert.equal(merged.projects.length, 1);
  assert.deepEqual(
    { ...sentry.checkCounts(merged.projects[0], NOW) },
    { verified: 0, failing: 0, unverified: 1, stale: 0, total: 1 },
  );
});

test("a monitored project with no declared checks gets the default '/' probe", () => {
  const merged = sentry.mergeDeclaredChecks(health(), [
    { project: "demo-site", monitored: true, checks: [] },
  ]);
  assert.equal(merged.projects[0].checks[0].check_path, "/");
  assert.equal(merged.projects[0].checks[0].state, "unverified");
});

test("an unmonitored project's declarations change nothing", () => {
  const merged = sentry.mergeDeclaredChecks(health(), [
    { project: "demo-site", monitored: false, checks: [{ path: "/api/me", name: "Guest auth" }] },
  ]);
  assert.equal(merged.projects.length, 0);
});

// A check removed from the manifest is never probed again, so its last
// sample must not render forever (twin's /health stayed "Failing" after
// the manifest dropped it). The declared set subtracts as well as adds.
test("a sampled check the manifest no longer declares disappears", () => {
  const h = health(
    project({}, [
      check({ name: null, state: "verified" }),
      check({
        check_path: "/health", name: null, state: "failing", ok: false,
        status_code: 404, error: "expected 200, got 404",
      }),
    ]),
  );
  assert.equal(h.projects[0].ok, false);
  const merged = sentry.mergeDeclaredChecks(h, [
    {
      project: "demo-site", monitored: true,
      checks: [{ path: "/", name: null }, { path: "/api/me", name: "Guest auth" }],
    },
  ]);
  const [p] = merged.projects;
  assert.deepEqual(
    p.checks.map((c) => c.check_path),
    ["/", "/api/me"],
  );
  // The declared sampled check keeps its sample; the declared unsampled
  // one joins as unverified; the stale failure is gone, incident and all.
  assert.equal(p.checks[0].state, "verified");
  assert.equal(p.checks[1].state, "unverified");
  assert.equal(p.ok, true);
  assert.deepEqual({ ...sentry.checkCounts(p, NOW) }, { verified: 1, failing: 0, unverified: 1, stale: 0, total: 2 });
  assert.deepEqual({ ...sentry.siteCounts(merged, [target()], NOW) }, { green: 0, total: 1, waiting: 1 });
  const tile = sentry.siteTile(merged, [target()], NOW);
  assert.equal(tile.text, "demo-site: 1 of 2 checks verified");
});

test("subtraction never touches an unmonitored project or one with no declared entry", () => {
  const stale = () =>
    project({}, [
      check({
        check_path: "/health", name: null, state: "failing", ok: false,
        status_code: 404, error: "expected 200, got 404",
      }),
    ]);
  const unmonitored = sentry.mergeDeclaredChecks(health(stale()), [
    { project: "demo-site", monitored: false, checks: [{ path: "/", name: null }] },
  ]);
  assert.deepEqual(
    unmonitored.projects[0].checks.map((c) => c.check_path),
    ["/health"],
  );
  const undeclared = sentry.mergeDeclaredChecks(health(stale()), [
    { project: "other-site", monitored: true, checks: [{ path: "/", name: null }] },
  ]);
  const demo = undeclared.projects.find((p) => p.project === "demo-site");
  assert.deepEqual(
    demo.checks.map((c) => c.check_path),
    ["/health"],
  );
  assert.equal(demo.ok, false);
});

test("a declared check that is still failing keeps the project failing after subtraction", () => {
  const h = health(
    project({}, [
      check({
        check_path: "/health", name: null, state: "failing", ok: false,
        status_code: 404, error: "expected 200, got 404",
      }),
      check({
        check_path: "/api/me", name: null, state: "failing", ok: false,
        status_code: 500, error: "expected 200, got 500",
      }),
    ]),
  );
  const merged = sentry.mergeDeclaredChecks(h, [
    { project: "demo-site", monitored: true, checks: [{ path: "/api/me", name: "Guest auth" }] },
  ]);
  const [p] = merged.projects;
  assert.deepEqual(
    p.checks.map((c) => c.check_path),
    ["/api/me"],
  );
  assert.equal(p.ok, false);
  assert.deepEqual({ ...sentry.checkCounts(p, NOW) }, { verified: 0, failing: 1, unverified: 0, stale: 0, total: 1 });
});

test("a declared name lands on the sampled check it belongs to", () => {
  const h = health(project({}, [check({ check_path: "/api/me", name: null, state: "verified" })]));
  const merged = sentry.mergeDeclaredChecks(h, [
    { project: "demo-site", monitored: true, checks: [{ path: "/api/me", name: "Guest auth" }] },
  ]);
  assert.equal(merged.projects[0].checks[0].name, "Guest auth");
  assert.equal(merged.projects[0].checks[0].state, "verified");
  assert.deepEqual({ ...sentry.siteCounts(merged, [target()], NOW) }, { green: 1, total: 1, waiting: 0 });
});
