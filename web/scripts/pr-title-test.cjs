/* eslint-disable @typescript-eslint/no-require-imports */
// PR titles on HQ's Open PRs page: listOpenPrs showed the *decision's*
// summary as each PR's title, so every PR one sprint decision opened was
// titled "Sprint 0 proposal for …". pr_sync keeps the PR's real GitHub
// title on the run record (pr_title).
//
// One Source of Truth PR 5 task 1 removed the last fallback: the
// decision summary is a different fact (the proposal's summary) and is
// never a PR title. A run sync hasn't titled renders "Not synced yet" —
// honest absence instead of a substituted fact. These source-level
// assertions pin both halves so the fallback can't quietly return.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const queries = fs.readFileSync(path.join(__dirname, "..", "lib", "queries.ts"), "utf8");
const syncPy = fs.readFileSync(
  path.join(__dirname, "..", "..", "src", "minions", "sync.py"),
  "utf8",
);

test("listOpenPrs takes the title from the synced pr_title only", () => {
  const start = queries.indexOf("export async function listOpenPrs");
  assert.ok(start >= 0, "listOpenPrs not found in queries.ts");
  const body = queries.slice(start, start + 2600);
  assert.match(body, /title:\s*str\("pr_title"\),/);
  assert.doesNotMatch(body, /title:[^,]*decision_summary/);
});

test("pr_sync stores the fetched PR title on the run record", () => {
  assert.match(syncPy, /"pr_title":\s*pr\.title or record\.pr_title/);
});
