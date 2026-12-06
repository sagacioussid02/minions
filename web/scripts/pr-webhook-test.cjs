/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #198: a merged tenant PR must reach HQ from the GitHub App webhook.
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
  vm.runInNewContext(compiled, { exports, require });
  return exports;
}

const { prStateUpdateFromEvent, applyPrStateUpdate } = load("lib/pr-webhook.ts");
const URL = "https://github.com/minionsy/hello-minions/pull/2";

function event(action, pr) {
  return { action, installation: { id: 42 }, pull_request: { html_url: URL, ...pr } };
}

test("a merged PR becomes merged with its merge time", () => {
  const update = prStateUpdateFromEvent(
    event("closed", { state: "closed", merged: true, merged_at: "2026-12-06T04:33:00Z" }),
  );
  assert.deepEqual({ ...update }, {
    installationId: 42,
    prUrl: URL,
    prState: "merged",
    mergedAt: "2026-12-06T04:33:00Z",
  });
});

test("a PR closed without merging becomes closed", () => {
  const update = prStateUpdateFromEvent(event("closed", { state: "closed", merged: false }));
  assert.equal(update.prState, "closed");
  assert.equal(update.mergedAt, null);
});

test("a reopened PR becomes open again", () => {
  assert.equal(prStateUpdateFromEvent(event("reopened", { state: "open" })).prState, "open");
});

test("events that do not change open/merged/closed are ignored", () => {
  for (const action of ["opened", "synchronize", "labeled", "edited", undefined]) {
    assert.equal(prStateUpdateFromEvent(event(action, { state: "open" })), null);
  }
});

test("an event without an installation is ignored", () => {
  const e = event("closed", { state: "closed", merged: true });
  delete e.installation;
  assert.equal(prStateUpdateFromEvent(e), null);
});

test("the update is limited to the installation's tenants and keeps the payload in step", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ text: strings.join("$"), values });
    return [{ decision_id: "c52a9670" }];
  };
  const n = await applyPrStateUpdate(db, {
    installationId: 42,
    prUrl: URL,
    prState: "merged",
    mergedAt: "2026-12-06T04:33:00Z",
  });
  assert.equal(n, 1);
  const { text, values } = calls[0];
  assert.match(text, /UPDATE engineer_runs/);
  assert.match(text, /tenant_github_installations/);
  assert.match(text, /'pr_state'/);
  assert.ok(values.includes(URL));
  assert.ok(values.includes(42));
});
