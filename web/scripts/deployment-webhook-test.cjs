/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #262 (tenant Site Sentry, D1/D2): a tenant's production URL comes
// only from its own repo's successful production deployment.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, URL, Date, JSON,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const jobs = load("lib/jobs.ts", { "./actions-dispatch": { dispatchTenantWorkflow: async () => true }, "./writer-stamp": { writerStamp: () => ({ writer_fleet: "web", writer_commit: "test-commit", writer_db: "test-endpoint/test-db" }) }, });
const { deploymentUpdateFromEvent, applyDeploymentUpdate, acceptableUrl, enqueueDeployChecks } = load(
  "lib/deployment-webhook.ts",
  { "./jobs": jobs },
);
const PAGES = "https://acme-labs.github.io/demo-site/";

// The shape GitHub sends for a GitHub Pages deploy.
function pagesEvent(overrides = {}) {
  return {
    action: "created",
    installation: { id: 42 },
    repository: { full_name: "acme-labs/demo-site" },
    deployment: { id: 7, sha: "abc1234", environment: "github-pages" },
    deployment_status: {
      state: "success",
      environment: "github-pages",
      environment_url: PAGES,
      created_at: "2026-12-09T21:00:00Z",
    },
    ...overrides,
  };
}

test("a successful GitHub Pages deploy yields the project URL", () => {
  assert.deepEqual({ ...deploymentUpdateFromEvent(pagesEvent()) }, {
    installationId: 42,
    repo: "acme-labs/demo-site",
    url: PAGES,
    sha: "abc1234",
    deploymentId: 7,
    seenAt: "2026-12-09T21:00:00Z",
  });
});

test("a deploy GitHub flags as production counts whatever its environment name", () => {
  const e = pagesEvent({
    deployment: { id: 8, sha: "def", environment: "prod-eu", production_environment: true },
    deployment_status: { state: "success", environment: "prod-eu", environment_url: "https://app.example.com" },
  });
  assert.equal(deploymentUpdateFromEvent(e).url, "https://app.example.com/");
});

test("only successful statuses count", () => {
  for (const state of ["pending", "in_progress", "queued", "failure", "error", "inactive"]) {
    const e = pagesEvent();
    e.deployment_status.state = state;
    assert.equal(deploymentUpdateFromEvent(e), null, state);
  }
});

test("preview environments are ignored", () => {
  const e = pagesEvent({
    deployment: { id: 9, sha: "x", environment: "Preview" },
    deployment_status: { state: "success", environment: "Preview", environment_url: "https://pr-3.example.app" },
  });
  assert.equal(deploymentUpdateFromEvent(e), null);
});

test("an event without an installation or repository is ignored", () => {
  const a = pagesEvent();
  delete a.installation;
  const b = pagesEvent();
  delete b.repository;
  assert.equal(deploymentUpdateFromEvent(a), null);
  assert.equal(deploymentUpdateFromEvent(b), null);
});

test("only https URLs on 443 without credentials are recorded", () => {
  assert.equal(acceptableUrl("http://acme-labs.github.io/"), null);
  assert.equal(acceptableUrl("https://acme-labs.github.io:8443/"), null);
  assert.equal(acceptableUrl("https://u:p@acme-labs.github.io/"), null);
  assert.equal(acceptableUrl("javascript:alert(1)"), null);
  assert.equal(acceptableUrl("not a url"), null);
  assert.equal(acceptableUrl(undefined), null);
  assert.equal(acceptableUrl("https://acme-labs.github.io:443/x#frag"), "https://acme-labs.github.io/x");
  const e = pagesEvent();
  e.deployment_status.environment_url = "http://acme-labs.github.io/demo-site/";
  assert.equal(deploymentUpdateFromEvent(e), null);
});

test("the write is scoped to the installation's tenants, the repo, and newer statuses", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [{ tenant_id: "tenant-a", project: "demo-site" }];
  };
  const projects = await applyDeploymentUpdate(db, deploymentUpdateFromEvent(pagesEvent()));
  assert.deepEqual(JSON.parse(JSON.stringify(projects)), [{ tenantId: "tenant-a", project: "demo-site" }]);
  const { text, values } = calls[0];
  assert.match(text, /UPDATE tenant_projects/);
  assert.match(text, /FROM tenant_github_installations gi\s+WHERE gi\.installation_id = \?/);
  assert.match(text, /lower\(tp\.manifest_json->'source'->>'repo'\) = lower\(\?\)/);
  assert.match(text, /production_url_seen_at'\)::timestamptz\s+<= \?::timestamptz/);
  assert.match(text, /'production_url_source', 'deployment'/);
  // #269: stored as ISO 8601, never Postgres's "…+00" text form.
  assert.match(text, /'production_url_seen_at', to_jsonb\(\?::timestamptz\)/);
  assert.doesNotMatch(text, /seen_at', \?::text/);
  assert.ok(values.includes(42));
  assert.ok(values.includes("acme-labs/demo-site"));
  assert.ok(values.includes(PAGES));
});

// ---- Chunk 4: one deploy check per deployed commit ---------------------------------

test("a deploy queues one delayed, single-attempt check keyed by commit", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [{ id: "job-1" }];
  };
  const update = deploymentUpdateFromEvent(pagesEvent());
  const n = await enqueueDeployChecks(db, update, [{ tenantId: "tenant-a", project: "demo-site" }]);
  assert.equal(n, 1);
  const { text, values } = calls[0];
  assert.match(text, /INSERT INTO jobs/);
  assert.match(text, /NOW\(\) \+ make_interval\(secs => \?::int\)/);
  assert.ok(values.includes(`site_sentry_deploy:tenant-a:demo-site:${update.sha}`));
  assert.ok(values.includes("site_sentry"));
  assert.ok(values.includes(60));
  assert.ok(values.includes(1)); // max_attempts
  const payload = JSON.parse(values.find((v) => typeof v === "string" && v.startsWith("{")));
  assert.equal(payload.sha, update.sha);
  assert.equal(payload.environment_url, PAGES);
});

test("a deploy without a commit, or that updated nothing, queues nothing", async () => {
  const db = async () => {
    throw new Error("should not query");
  };
  const update = deploymentUpdateFromEvent(pagesEvent());
  assert.equal(await enqueueDeployChecks(db, { ...update, sha: null }, [{ tenantId: "t", project: "p" }]), 0);
  assert.equal(await enqueueDeployChecks(db, update, []), 0);
});

test("other enqueues keep running now with the default attempts", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push(values);
    return [{ id: "j" }];
  };
  await jobs.enqueueJob(db, { tenantId: "t", kind: "scrum", project: "p", dedupeKey: "k" });
  assert.ok(calls[0].includes(0));
  assert.ok(calls[0].includes(3));
});
