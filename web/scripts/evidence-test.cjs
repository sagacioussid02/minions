/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 2: "Show me why" evidence. The derivations are pure functions
// of the payloads HQ already stores — these tests pin the honesty contract:
// an item appears only when the payload carries it, and expected-but-absent
// evidence is named as missing, never invented.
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
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const evidence = load("lib/evidence.ts", { "./sentry": load("lib/sentry.ts") });

const ev = (event, over = {}) => ({
  id: 1,
  ts: "2026-12-14T17:00:00.000Z",
  event,
  project: "hello-minions",
  role: "engineer",
  decision_id: null,
  decision_summary: null,
  crew: null,
  run_id: null,
  error: null,
  payload: null,
  ...over,
});

test("PR event with a pr_url shows the link; absent diff stats are named missing", () => {
  const e = evidence.eventEvidence(
    ev("pr_merged", { payload: { pr_url: "https://github.com/o/r/pull/42" } }),
  );
  assert.equal(e.kind, "pr");
  const pr = e.items.find((i) => i.label === "Pull request");
  assert.equal(pr.value, "#42");
  assert.equal(pr.href, "https://github.com/o/r/pull/42");
  assert.ok(e.missing.some((m) => m.includes("diff stats")));
  assert.ok(e.missing.some((m) => m.includes("test output")));
});

test("PR event whose payload carries diff stats shows them, no missing note", () => {
  const e = evidence.eventEvidence(
    ev("pr_opened", {
      payload: { pr_url: "https://github.com/o/r/pull/7", additions: 12, deletions: 3, changed_files: 2 },
    }),
  );
  const diff = e.items.find((i) => i.label === "Diff");
  assert.equal(diff.value, "+12 · −3 · 2 files");
  assert.ok(!e.missing.some((m) => m.includes("diff stats")));
});

test("PR event without a pr_url names the link as missing", () => {
  const e = evidence.eventEvidence(ev("pr_merged"));
  assert.ok(e.missing.some((m) => m.includes("PR link")));
});

test("failure event shows the recorded error text verbatim", () => {
  const e = evidence.eventEvidence(
    ev("job_dead", { error: "boom: sandbox gone", payload: { kind: "scrum", attempt: 3, max_attempts: 3 } }),
  );
  assert.equal(e.kind, "failure");
  assert.equal(e.items.find((i) => i.label === "Error").value, "boom: sandbox gone");
  assert.equal(e.items.find((i) => i.label === "Attempt").value, "3 of 3");
  assert.equal(e.missing.length, 0);
});

test("failure event without error text says so instead of inventing one", () => {
  const e = evidence.eventEvidence(ev("crew_failed"));
  assert.ok(e.missing.some((m) => m.includes("error text")));
});

test("health event shows URL and probe error; recovered needs no error", () => {
  const down = evidence.eventEvidence(
    ev("site_down", { error: "HTTP 500", payload: { url: "https://x.example", emailed: true } }),
  );
  assert.equal(down.kind, "health");
  assert.equal(down.items.find((i) => i.label === "Checked URL").value, "https://x.example");
  assert.equal(down.items.find((i) => i.label === "Owner emailed").value, "yes");
  const up = evidence.eventEvidence(ev("site_recovered", { payload: { url: "https://x.example" } }));
  assert.equal(up.missing.length, 0);
});

test("non-claim events have no evidence panel", () => {
  assert.equal(evidence.eventEvidence(ev("crew_checkin")), null);
  assert.equal(evidence.eventEvidence(ev("scrum_created")), null);
});

const check = (over) => ({
  check_path: "/",
  name: null,
  state: "verified",
  ok: true,
  status_code: 200,
  latency_ms: 123.4,
  error: null,
  last_check_at: "2026-12-14T17:00:00.000Z",
  last_ok_at: "2026-12-14T17:00:00.000Z",
  last_failed_at: null,
  p50_ms_24h: 100,
  p99_ms_24h: 300,
  uptime_24h: 100,
  samples_24h: 10,
  ...over,
});

test("health check evidence: verified shows the recorded status and latency", () => {
  // Explicit as-of (#794 re-review): the sample is fresh at this instant.
  const out = evidence.healthCheckEvidence({
    projects: [{ project: "p", ok: true, checks: [check({})], cert_expires_at: null, cert_days_until: null, cert_severity: null }],
    renewals: [],
  }, new Date("2026-12-14T17:05:00.000Z"));
  assert.equal(out.length, 1);
  assert.equal(out[0].detail, "HTTP 200 · 123 ms");
});

test("health check evidence: failing shows its error; unverified shows the honest absence", () => {
  const out = evidence.healthCheckEvidence({
    projects: [
      {
        project: "p",
        ok: false,
        checks: [
          check({ check_path: "/api/me", name: "Guest auth", state: "failing", ok: false, status_code: 500, error: "HTTP 500 from origin" }),
          check({ check_path: "/webhooks", state: "unverified", ok: false, status_code: null, latency_ms: null }),
        ],
        cert_expires_at: null,
        cert_days_until: null,
        cert_severity: null,
      },
    ],
    renewals: [],
  });
  assert.equal(out[0].label, "Guest auth");
  assert.equal(out[0].detail, "HTTP 500 from origin");
  assert.match(out[1].detail, /no probe sample/);
});
