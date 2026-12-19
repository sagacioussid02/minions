/* eslint-disable @typescript-eslint/no-require-imports */
// leadership-kpis task 1: the PE's design questions stay off the owner's surfaces.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8").replace(/\s+/g, " ");

const HELD =
  "AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer' " +
  "AND payload->>'escalated_at' IS NULL " +
  "AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))";

for (const file of ["lib/needs-you.ts", "lib/upcoming.ts", "lib/question-overlay.ts", "lib/queries.ts"]) {
  test(`${file} leaves the PE's questions out`, () => {
    assert.ok(read(file).includes(HELD));
  });
}

test("the project page shows the PE's queue", () => {
  assert.match(read("app/hq/projects/[slug]/page.tsx"), /<PeQueuePanel questions=\{peQueue\}/);
});
