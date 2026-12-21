/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #335: a crew member's profile shows their own work, with sprint or
// issue, effort and outcome.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "..", "lib/agent-work.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = {};
vm.runInNewContext(compiled, { exports: mod, require });

const row = (over = {}) => ({
  kind: "built",
  at: "2026-12-02T10:00:00Z",
  project: "demo-app",
  decision_id: "d1",
  summary: "Issue #7: Add a preview screen",
  task_title: null,
  sprint_number: null,
  estimated_effort: null,
  status: "executed",
  pr_url: "https://github.com/acme/demo-app/pull/12",
  run: { pr_number: 12, pr_state: "open", files_changed: ["a.ts", "b.ts"], iteration_count: "1" },
  cost_usd: 0.1634,
  ...over,
});

test("a built item says what, which issue, the effort and the PR's state", () => {
  const w = mod.workLine(row());
  assert.equal(w.title, "Add a preview screen");
  assert.equal(w.issue, "Issue #7");
  assert.equal(w.sprint, null);
  assert.equal(w.outcome, "PR #12 open");
  assert.equal(w.facts.join(" | "), "2 files | 1 rework round | $0.16");
});

test("a task brings its sprint and estimate, and merged wins", () => {
  const w = mod.workLine(
    row({ task_title: "Wire the form", sprint_number: 9, estimated_effort: "s", run: { pr_number: 3, pr_state: "merged" } }),
  );
  assert.equal(w.title, "Wire the form");
  assert.equal(w.sprint, "Sprint 9");
  assert.equal(w.facts[0], "estimated S");
  assert.equal(w.outcome, "PR #3 merged");
  assert.equal(w.tone, "good");
});

test("a stopped run says why, and an unverified PR URL is not linked", () => {
  const w = mod.workLine(
    row({ summary: null, pr_url: null, run: { skipped: true, skip_reason: "edit anchors do not match" } }),
  );
  assert.equal(w.outcome, "Stopped before a PR");
  assert.equal(w.detail, "edit anchors do not match");
  assert.equal(w.title, "Run with no recorded task or title");
  assert.equal(mod.workLine(row({ run: { pr_url_unverified: "nope" } })).pr_url, null);
});

test("proposals and assignments, newest first and capped", () => {
  const lines = mod.workLines(
    [
      row({ kind: "proposed", run: null, pr_url: null, status: "timed_out", at: "2026-11-01T00:00:00Z" }),
      row({ kind: "assigned", run: null, pr_url: null, status: "blocked", at: "2026-12-01T00:00:00Z" }),
    ],
    1,
  );
  assert.equal(lines.length, 1);
  assert.equal(lines[0].outcome, "blocked");
  assert.equal(
    mod.workLine(row({ kind: "proposed", run: null, status: "timed_out" })).outcome,
    "Timed out without an answer",
  );
});

test("an open PR shows its merge requirements and what it waits on (engineer-loop D4)", () => {
  const w = mod.workLine(
    row({
      run: {
        pr_number: 12,
        pr_state: "open",
        waiting_on: "QA Engineer requested changes",
        requirements: [
          { name: "peer", met: true, detail: "Engineer (peer review) approved" },
          { name: "qa", met: false, detail: "QA Engineer requested changes" },
          { name: "verification", met: null, detail: "self-verification has not run on the head" },
          { name: 7 },
        ],
      },
    }),
  );
  assert.equal(w.detail, "Waits on: QA Engineer requested changes");
  assert.equal(
    w.requirements.map((r) => `${r.label}:${r.met}`).join(" | "),
    "Peer review:true | QA:false | Self-verification:null",
  );
  const merged = mod.workLine(row({ run: { pr_number: 12, pr_state: "merged", requirements: [{ name: "qa", met: true }] } }));
  assert.equal(merged.requirements.length, 0);
  const old = mod.workLine(row());
  assert.equal(old.requirements.length, 0);
  assert.equal(old.detail, null);
});
