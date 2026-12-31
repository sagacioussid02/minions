/* eslint-disable @typescript-eslint/no-require-imports */
// #810: exercise the actual page -> panel -> target/check rows. The target
// inventory includes projects still discovering their deployments.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, URL, console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sentry = load("lib/sentry.ts");
const sentryTargets = load("components/sentry/SentryTargets.tsx", { "@/lib/sentry": sentry });

function target(project, withUrl = false) {
  return {
    project, repo: `acme/${project}`,
    url: withUrl ? "https://example.github.io/" : null,
    source: withUrl ? "deployment" : null,
    seenAt: null,
    lastOutcome: withUrl ? "1 checks ok" : "no URL yet: no successful production deployment found",
    lastRunAt: null,
  };
}

function check(over = {}) {
  const fresh = new Date(Date.now() - 60_000).toISOString();
  return {
    check_path: "/", name: null, state: "verified", ok: true,
    status_code: 200, latency_ms: 120, error: null,
    last_check_at: fresh, last_ok_at: fresh, last_failed_at: null,
    p50_ms_24h: 120, p99_ms_24h: 120, uptime_24h: 1, samples_24h: 1, incident: null,
    ...over,
  };
}
function sample(project, checks = [check()]) {
  return {
    project, ok: checks.every((c) => c.ok), checks,
    cert_expires_at: null, cert_days_until: null, cert_severity: null,
  };
}
const view = (targets = [], projects = []) => ({ targets, projects, renewals: [] });

async function render(initial, refreshed, isError = false) {
  // Exercise the actual server page's tenant entry and its initial composite
  // payload, followed by a real panel render with the query result substituted.
  const panel = load("components/sentry/SiteHealthPanel.tsx", {
    "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: refreshed ?? initialData, isError }) },
    "@/lib/sentry": sentry,
    "./SentryTargets": sentryTargets,
  });
  const page = load("app/hq/sentry/page.tsx", {
    "@/components/sentry/SiteHealthPanel": panel,
    "@/lib/db": { sql: () => "scoped-db" },
    "@/lib/queries": {
      listSiteHealth: async () => ({ projects: initial.projects, renewals: initial.renewals }),
    },
    "@/lib/sentry": {
      loadSentryTargets: async (db, tenant) => {
        assert.equal(db, "scoped-db");
        assert.equal(tenant, "tenant-a");
        return initial.targets;
      },
    },
    "@/lib/tenant": { getCurrentTenant: async () => ({ tenant_id: "tenant-a" }) },
  });
  return renderToStaticMarkup(await page.default());
}
const header = (html) => html.match(/<p data-sentry-overview[^>]*>([^<]+)<\/p>/)?.[1];
const count = (html, marker) => (html.match(new RegExp(marker + '="', "g")) ?? []).length;

test("#810: three listed projects, one with checks, exactly one verified check", async () => {
  const html = await render(view(
    [target("hello-minions", true), target("go-tally"), target("ts-tally")],
    [sample("hello-minions")],
  ));
  assert.equal(header(html), "3 projects listed · 1 project with checks · 1 / 1 check verified");
  assert.equal(count(html, "data-sentry-target"), 3);
  assert.equal(count(html, "data-sentry-check-project"), 1);
  assert.equal((html.match(/No successful production deployment discovered yet/g) ?? []).length, 2);
  assert.doesNotMatch(html, /No deployment yet/);
});

test("#810: a refreshed inventory and check rows update the headline together", async () => {
  const old = view([target("old", true)], [sample("old")]);
  const next = view([target("new", true), target("pending")], [
    sample("new", [check(), check({ check_path: "/db", ok: false, state: "failing" })]),
  ]);
  const html = await render(old, next);
  assert.equal(header(html), "2 projects listed · 1 project with checks · 1 / 2 checks verified");
  assert.equal(count(html, "data-sentry-target"), 2);
  assert.equal(count(html, "data-sentry-check-project"), 1);
  assert.doesNotMatch(html, /data-sentry-target="old"/);
  assert.match(html, /1 failing/);
});

test("#810: a legacy sample-only project is listed too, without double-counting the target with checks", async () => {
  const html = await render(view([target("one", true)], [sample("one"), sample("legacy")]));
  assert.equal(header(html), "2 projects listed · 2 projects with checks · 2 / 2 checks verified");
  assert.equal(count(html, "data-sentry-target"), 1);
  assert.equal(count(html, "data-sentry-check-project"), 2);
});

test("#810: pending discovery, singular inventory, zero checks, and zero inventory are truthful", async () => {
  const pending = await render(view([target("pending")]));
  assert.equal(header(pending), "1 project listed · 0 projects with checks · No checks reported yet");
  assert.equal(count(pending, "data-sentry-target"), 1);
  assert.equal(count(pending, "data-sentry-check-project"), 0);
  const empty = await render(view());
  assert.equal(header(empty), "0 projects listed · 0 projects with checks · No checks reported yet");
  assert.equal(count(empty, "data-sentry-target"), 0);
});

test("#810: a retained stale cache keeps list/count aligned and reclassifies evidence", async () => {
  const old = "2020-01-01T00:00:00.000Z";
  const cached = view([target("one", true)], [sample("one", [
    check({ last_check_at: old, last_ok_at: old }),
    check({ check_path: "/db", ok: false, state: "failing", last_check_at: old }),
  ])]);
  const html = await render(cached, cached, true);
  assert.equal(header(html), "1 project listed · 1 project with checks · 0 / 2 checks verified");
  assert.match(html, /Couldn&#x27;t refresh site health/);
  assert.match(html, /1 stale/);
  assert.match(html, /1 failing/);
});
