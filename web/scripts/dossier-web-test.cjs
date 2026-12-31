/* eslint-disable @typescript-eslint/no-require-imports */
// dossier-at-onboarding task 6: the dossier on the project page and the
// owner's answer on a dossier pull request. pickAccepted must pick what
// src/minions/dossiers/accepted.py picks; citations link only where there is
// somewhere true to go; approving or declining a dossier ask queues the PR
// review sweep, never an engineer run.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    console,
    JSON,
    Date,
    Object,
    String,
    encodeURIComponent,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const dossier = load("lib/dossier.ts", { "./db": { sql: () => async () => [] } });
const row = (id, status, at, crew = "discoverer/v2") => ({
  id,
  status,
  crew_version: crew,
  generated_at: at,
  commit_sha: "a".repeat(40),
  markdown: "",
  pr_url: null,
  pr_number: null,
});

test("pickAccepted: settled beats a newer draft, QA and rejected never count", () => {
  const rows = [
    row("kept", "kept", "2026-01-01T00:00:00Z"),
    row("draft", "drafted", "2026-03-01T00:00:00Z"),
    row("qa", "merged", "2026-04-01T00:00:00Z", dossier.QA_CREW_VERSION),
    row("rej", "rejected", "2026-05-01T00:00:00Z"),
  ];
  assert.equal(dossier.pickAccepted(rows).id, "kept");
  assert.equal(dossier.pickAccepted(rows.slice(1)).id, "draft");
  assert.equal(dossier.pickAccepted(rows.slice(2)), null);
});

test("pickAccepted: the newest of the best kind wins (as accepted.py's max)", () => {
  const rows = [
    row("old", "merged", "2026-01-01T00:00:00Z"),
    row("new", "kept", "2026-02-01T00:00:00Z"),
    row("pr", "pr_open", "2026-03-01T00:00:00Z"),
  ];
  assert.equal(dossier.pickAccepted(rows).id, "new");
});

test("the Python reader has the same tiers", () => {
  const py = read("../src/minions/dossiers/accepted.py");
  assert.match(py, /SETTLED/);
  assert.match(py, /VERIFIED/);
  assert.match(py, /max\(found, key=lambda d: d\.generated_at\)/);
});

test("dossierSections: known sections in order, frontmatter and empty ones dropped", () => {
  const md = [
    "---",
    "crew_version: discoverer/v2",
    "---",
    "# Purpose",
    "A tool. `owner:onboarding`",
    "# Functional requirements",
    "",
    "# Build & run",
    "- `npm test` `package.json:5-7`",
    "# Notes nobody asked for",
    "ignored",
  ].join("\n");
  const s = dossier.dossierSections(md);
  assert.equal(s.map((x) => x.title).join("|"), "Purpose|Build & run");
  assert.match(s[1].body, /ignored/);
});

test("linePieces: file citations link to the commit, labels stay labels", () => {
  const sha = "b".repeat(40);
  const p = dossier.linePieces(
    "Uses `src/app.ts:10-12`, `commits:dev->main` and `branch-protection:main` (inferred) via `npm`",
    "acme/widget",
    sha,
  );
  const cites = p.filter((x) => x.kind === "cite");
  assert.equal(cites[0].href, `https://github.com/acme/widget/blob/${sha}/src/app.ts#L10-L12`);
  assert.equal(cites[1].href, "https://github.com/acme/widget/commits/main");
  assert.equal(cites[2].href, null);
  assert.ok(p.some((x) => x.kind === "inferred"));
  assert.ok(p.some((x) => x.kind === "code" && x.text === "npm"));
  const noRepo = dossier.linePieces("`a.py:3`", null, sha);
  assert.equal(noRepo[0].href, null);
});

test("dossierState: honest words, no dates", () => {
  const d = row("x", "pr_open", "2026-01-01T00:00:00Z");
  assert.equal(dossier.dossierState(null, null, "running"), "The crew is reading the code.");
  assert.match(dossier.dossierState(d, { id: "1", status: "pending", blocked: null }, null), /Waiting for you/);
  assert.match(
    dossier.dossierState(d, { id: "1", status: "approved", blocked: "someone pushed" }, null),
    /not merged: someone pushed/,
  );
  assert.match(dossier.dossierState({ ...d, status: "kept" }, null, null), /still uses/);
});

test("the answer route: pending dossier_merge only, tenant-scoped, queues pr_review", () => {
  const src = read("app/api/decisions/[id]/dossier/route.ts");
  assert.match(src, /status = 'pending'/);
  assert.match(src, /tenant_id = \$\{tenant\.tenant_id\}/);
  assert.match(src, /rows\[0\]\?\.type !== "dossier_merge"/);
  assert.match(src, /kind: "pr_review"/);
  assert.match(src, /prReviewKey\(tenant\.tenant_id\)/);
  assert.doesNotMatch(src, /execute_approved|recordEngineerDispatch/);
});

test("prReviewKey matches the Python pr_review_key", () => {
  const jobs = read("lib/jobs.ts");
  assert.match(jobs, /return `\$\{tenantId\}:pr_review`;/);
  const py = read("../src/minions/jobs/models.py");
  assert.match(py, /PR_REVIEW = "pr_review"/);
  assert.match(py, /def pr_review_key[^\n]*\n\s+return f"\{tenant_id\}:\{JobKind\.PR_REVIEW\.value\}"/);
});

test("the decision page shows the PR for a dossier ask and hides the plan", () => {
  const page = read("app/hq/decisions/[id]/page.tsx");
  assert.match(page, /d\.type === "dossier_merge"/);
  assert.match(page, /DossierAskButtons/);
  assert.match(page, /dossier_merge_blocked/);
});

test("the inbox links a dossier ask to its decision page", () => {
  const inbox = load("lib/decisions-inbox.ts", { "./schemas": load("lib/schemas.ts") });
  assert.equal(
    inbox.approvalHref({ project: "p", sprint_number: 2, type: "dossier_merge", decision_id: "d1" }),
    "/hq/decisions/d1",
  );
  assert.notEqual(inbox.approvalHref({ project: "p", sprint_number: 2, type: "sprint_plan", decision_id: "d1" }), "/hq/decisions/d1");
});

test("the project page shows the dossier", () => {
  const page = read("app/hq/projects/[slug]/page.tsx");
  assert.match(page, /loadProjectDossier/);
  assert.match(page, /<DossierPanel/);
});
