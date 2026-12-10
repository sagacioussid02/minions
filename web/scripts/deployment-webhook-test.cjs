/* eslint-disable @typescript-eslint/no-require-imports */
// Epic #262 (tenant Site Sentry, D1/D2): a tenant's production URL comes
// only from its own repo's successful production deployment.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require, URL, Date });
  return exports;
}

const { deploymentUpdateFromEvent, applyDeploymentUpdate, acceptableUrl } = load(
  "lib/deployment-webhook.ts",
);
const PAGES = "https://minionsy.github.io/hello-minions/";

// The shape GitHub sends for a GitHub Pages deploy.
function pagesEvent(overrides = {}) {
  return {
    action: "created",
    installation: { id: 42 },
    repository: { full_name: "minionsy/hello-minions" },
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
    repo: "minionsy/hello-minions",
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
  assert.equal(acceptableUrl("http://minionsy.github.io/"), null);
  assert.equal(acceptableUrl("https://minionsy.github.io:8443/"), null);
  assert.equal(acceptableUrl("https://u:p@minionsy.github.io/"), null);
  assert.equal(acceptableUrl("javascript:alert(1)"), null);
  assert.equal(acceptableUrl("not a url"), null);
  assert.equal(acceptableUrl(undefined), null);
  assert.equal(acceptableUrl("https://minionsy.github.io:443/x#frag"), "https://minionsy.github.io/x");
  const e = pagesEvent();
  e.deployment_status.environment_url = "http://minionsy.github.io/hello-minions/";
  assert.equal(deploymentUpdateFromEvent(e), null);
});

test("the write is scoped to the installation's tenants, the repo, and newer statuses", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return [{ project: "hello-minions" }];
  };
  const projects = await applyDeploymentUpdate(db, deploymentUpdateFromEvent(pagesEvent()));
  assert.deepEqual([...projects], ["hello-minions"]);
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
  assert.ok(values.includes("minionsy/hello-minions"));
  assert.ok(values.includes(PAGES));
});
