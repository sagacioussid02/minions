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
const URL = "https://github.com/acme-labs/demo-site/pull/2";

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

// First-user test M3/B3: the owner's GitHub review reaches HQ when it is
// submitted, not at the next hourly sync.
const { reviewUpdateFromEvent, applyReviewUpdate } = load("lib/pr-webhook.ts");

test("a person's submitted request for changes is a review update", () => {
  const u = reviewUpdateFromEvent({
    action: "submitted",
    installation: { id: 7 },
    review: { state: "CHANGES_REQUESTED", submitted_at: "2026-12-23T03:54:00Z", user: { type: "User" } },
    pull_request: { html_url: "https://github.com/duetclaude/wordtally/pull/5" },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(u)), {
    installationId: 7,
    prUrl: "https://github.com/duetclaude/wordtally/pull/5",
    reviewState: "changes_requested",
    submittedAt: "2026-12-23T03:54:00Z",
  });
});

test("comments, edits and bot reviews are not review updates", () => {
  const base = { installation: { id: 7 }, pull_request: { html_url: "https://x/pull/1" } };
  assert.equal(reviewUpdateFromEvent({ ...base, action: "submitted", review: { state: "COMMENTED" } }), null);
  assert.equal(reviewUpdateFromEvent({ ...base, action: "edited", review: { state: "APPROVED" } }), null);
  assert.equal(
    reviewUpdateFromEvent({ ...base, action: "submitted", review: { state: "APPROVED", user: { type: "Bot" } } }),
    null,
  );
});

test("an approval never overwrites a standing request for changes; the write is tenant-scoped", async () => {
  let text = "";
  const db = async (strings) => {
    text = strings.join("?");
    return [];
  };
  await applyReviewUpdate(db, { installationId: 7, prUrl: "https://x/pull/1", reviewState: "approved", submittedAt: null });
  assert.match(text, /<> 'changes_requested'/);
  assert.match(text, /tenant_github_installations/);
});
