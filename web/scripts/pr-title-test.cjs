/* eslint-disable @typescript-eslint/no-require-imports */
// PR titles on HQ's Open PRs page: listOpenPrs showed the *decision's*
// summary as each PR's title, so every PR one sprint decision opened was
// titled "Sprint 0 proposal for …". pr_sync now keeps the PR's real
// GitHub title on the run record (pr_title) and the list must prefer it,
// keeping the decision summary only as the never-synced fallback.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const queries = fs.readFileSync(path.join(__dirname, "..", "lib", "queries.ts"), "utf8");
const syncPy = fs.readFileSync(
  path.join(__dirname, "..", "..", "src", "minions", "sync.py"),
  "utf8",
);

test("listOpenPrs prefers the synced pr_title over the decision summary", () => {
  const start = queries.indexOf("export async function listOpenPrs");
  assert.ok(start >= 0, "listOpenPrs not found in queries.ts");
  const body = queries.slice(start, start + 1600);
  assert.match(body, /title:\s*str\("pr_title"\)\s*\?\?\s*r\.decision_summary/);
});

test("pr_sync stores the fetched PR title on the run record", () => {
  assert.match(syncPy, /"pr_title":\s*pr\.title or record\.pr_title/);
});
