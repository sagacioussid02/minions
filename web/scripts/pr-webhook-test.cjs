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

// Review of #602: a review delivery is a hint. It writes no review state; it
// stamps when a review event arrived and pulls the tenant's PR sync forward.
// The sync replays the whole review list (src/minions/review_state.py).
const { reviewHintFromEvent, applyReviewHint, prSyncKey } = load("lib/pr-webhook.ts");

test("review events become a hint carrying no review state", () => {
  const hint = reviewHintFromEvent({
    action: "submitted",
    installation: { id: 7 },
    review: { state: "CHANGES_REQUESTED" },
    pull_request: { html_url: "https://github.com/duetclaude/wordtally/pull/5" },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(hint)), {
    installationId: 7,
    prUrl: "https://github.com/duetclaude/wordtally/pull/5",
  });
  // A dismissal also asks for the canonical read; unrelated actions do not.
  assert.ok(reviewHintFromEvent({ action: "dismissed", installation: { id: 7 }, pull_request: { html_url: "u" } }));
  assert.equal(reviewHintFromEvent({ action: "requested", installation: { id: 7 }, pull_request: { html_url: "u" } }), null);
  assert.equal(prSyncKey("t1"), "t1:pr_sync");
});

test("the hint's SQL never writes gh_review_state", async () => {
  const texts = [];
  const db = async (strings) => {
    texts.push(strings.join("?"));
    return [{ tenant_id: "t1" }];
  };
  await applyReviewHint(db, { installationId: 7, prUrl: "https://x/pull/1" });
  assert.ok(texts.every((t) => !/gh_review_state/.test(t)));
  assert.match(texts[0], /gh_review_event_at/);
  assert.match(texts[1], /LEAST\(jobs\.run_at, NOW\(\)\)/);
});

// The same transitions against real SQL, when PGlite is available (it is not
// a project dependency; NODE_PATH can provide it).
let PGlite = null;
try {
  ({ PGlite } = require("@electric-sql/pglite"));
} catch {
  PGlite = null;
}

const SCHEMA = [
  "CREATE TABLE tenant_github_installations (tenant_id uuid, installation_id bigint)",
  "CREATE TABLE engineer_runs (decision_id text, tenant_id uuid, pr_url text, payload jsonb)",
  "CREATE TABLE jobs (id serial, tenant_id uuid, project text, kind text, dedupe_key text, payload jsonb, run_at timestamptz, status text DEFAULT 'pending', writer_fleet text, writer_commit text, writer_db text)",
  "CREATE UNIQUE INDEX jobs_dedupe ON jobs (dedupe_key) WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running')",
  "INSERT INTO tenant_github_installations VALUES ('11111111-1111-4111-8111-111111111111', 7), ('22222222-2222-4222-8222-222222222222', 8)",
  "INSERT INTO engineer_runs VALUES ('a', '11111111-1111-4111-8111-111111111111', 'https://x/pull/5', '{\"gh_review_state\":\"approved\"}'), ('b', '22222222-2222-4222-8222-222222222222', 'https://x/pull/5', '{\"gh_review_state\":\"changes_requested\"}')",
  "INSERT INTO jobs (tenant_id, kind, dedupe_key, payload, run_at) VALUES ('11111111-1111-4111-8111-111111111111', 'pr_sync', '11111111-1111-4111-8111-111111111111:pr_sync', '{}', NOW() + interval '50 minutes')",
];

test(
  "against Postgres: delayed and replayed deliveries leave canonical state alone; one sync job, pulled forward; other tenants untouched",
  { skip: PGlite ? false : "PGlite not installed" },
  async () => {
    const pg = new PGlite();
    for (const stmt of SCHEMA) await pg.query(stmt);
    const db = async (strings, ...values) => {
      let text = "";
      strings.forEach((s, i) => {
        text += s + (i < values.length ? `$${i + 1}` : "");
      });
      return (await pg.query(text, values)).rows;
    };
    const hint = { installationId: 7, prUrl: "https://x/pull/5" };
    // A delayed old delivery, a replay of it, then a newer one.
    for (let i = 0; i < 3; i += 1) await applyReviewHint(db, hint);

    const runs = (await pg.query("SELECT decision_id, payload FROM engineer_runs ORDER BY decision_id")).rows;
    assert.equal(runs[0].payload.gh_review_state, "approved", "the canonical state is the sync's alone");
    assert.ok(runs[0].payload.gh_review_event_at, "the hint is stamped");
    assert.equal(runs[1].payload.gh_review_state, "changes_requested");
    assert.equal(runs[1].payload.gh_review_event_at, undefined, "another tenant's run is untouched");

    const jobs = (await pg.query("SELECT tenant_id, run_at <= NOW() AS due FROM jobs")).rows;
    assert.equal(jobs.length, 1, "one pending sync job, however many deliveries");
    assert.equal(jobs[0].due, true, "the waiting sync was pulled forward to now");
    await pg.close();
  },
);
