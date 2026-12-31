/* eslint-disable @typescript-eslint/no-require-imports */
// project-direction A3: the project page says what changed, briefly. Only
// merged work counts; in progress and the numbers come from records; a
// summary older than the newest merge says it is updating.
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
  vm.runInNewContext(compiled, { exports, require, Date, Map });
  return exports;
}
const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

const wc = load("lib/what-changed.ts");

test("a summary older than the newest merge is stale; none at all is stale once work merged", () => {
  const s = { through_merged_at: "2026-12-10T10:00:00.000Z" };
  assert.equal(wc.summaryIsStale(s, "2026-12-10T11:00:00.000Z"), true);
  assert.equal(wc.summaryIsStale(s, "2026-12-10T10:00:00.000Z"), false);
  assert.equal(wc.summaryIsStale(null, "2026-12-10T10:00:00.000Z"), true);
  assert.equal(wc.summaryIsStale(null, null), false);
});

test("in progress is at most two facts", () => {
  assert.deepEqual(
    [...wc.inProgressPoints({ open_prs: 2, pending_sprint: 5, approved_not_started: null })],
    ["2 pull requests open for review", "Sprint 5 is waiting on your approval"],
  );
  assert.deepEqual(
    [...wc.inProgressPoints({ open_prs: 0, pending_sprint: 5, approved_not_started: 4 })],
    ["Sprint 4 approved; the engineer hasn't opened its PR yet"],
  );
  assert.equal(wc.inProgressPoints({ open_prs: 0, pending_sprint: null, approved_not_started: null }).length, 0);
});

test("the numbers line", () => {
  assert.equal(
    wc.numbersLine({ sprints_proposed: 4, sprints_approved: 2, sprints_held: 1, prs_merged: 1, questions: 0, spend_usd: 3.1 }),
    "4 sprints proposed · 2 approved · 1 held or withdrawn · 1 PR merged · 0 questions asked · $3.10 spent",
  );
});

test("each point's evidence is its PRs; an unknown number still shows, unlinked", () => {
  const merged = [{ number: 12, url: "https://example.test/pr/12", merged_at: "2026-12-10T10:00:00.000Z" }];
  const ev = wc.evidenceFor({ text: "x", prs: [12, 99], area: "behaviour" }, merged);
  assert.equal(ev[0].url, "https://example.test/pr/12");
  assert.equal(ev[1].url, null);
});

test("lists are capped at five", () => {
  const many = Array.from({ length: 8 }, (_, i) => ({ text: `p${i}`, prs: [1], area: "behaviour" }));
  assert.equal(wc.capped(many).length, 5);
});

test("nothing merged says what is waiting", () => {
  assert.equal(
    wc.emptyChangesLine({ open_prs: 0, pending_sprint: 1, approved_not_started: null }),
    "Nothing merged yet. Sprint 1 is waiting on your approval.",
  );
});

test("the page is real now, tenant-scoped, and has no header of its own", () => {
  const page = read("app/hq/projects/[slug]/page.tsx");
  assert.doesNotMatch(page, /redirect\(/);
  assert.match(page, /No project found/);
  assert.doesNotMatch(page, /<header/);
  const loader = read("lib/project-page.ts");
  const queries = loader.split("db`").slice(1);
  assert.ok(queries.length >= 6);
  for (const q of queries) assert.match(q, /tenant_id = \$\{tenantId\}::uuid/);
  assert.doesNotMatch(loader, /payload->>'body'|'body'/);
});

test("Home links each project's page", () => {
  const home = read("app/hq/page.tsx");
  assert.match(home, /href=\{`\/hq\/projects\/\$\{encodeURIComponent\(p\.slug\)\}`\}/);
});

test("spend not yet tied to a run is named, never hidden (run-records D5)", () => {
  const base = { sprints_proposed: 1, sprints_approved: 1, sprints_held: 0, prs_merged: 0, questions: 0 };
  assert.match(wc.numbersLine({ ...base, spend_usd: 1.5, unattributed_usd: 0.25 }), /\$1\.50 spent \(\$0\.25 with no run recorded\)/);
  assert.doesNotMatch(wc.numbersLine({ ...base, spend_usd: 1.5, unattributed_usd: 0 }), /with no run recorded/);
});
