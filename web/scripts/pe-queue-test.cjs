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

for (const file of ["lib/questions-waiting.ts", "lib/upcoming.ts", "lib/queries.ts"]) {
  test(`${file} leaves the PE's questions out`, () => {
    assert.ok(read(file).includes(HELD));
  });
}

// #789: Home's count and the overlay's rows come from the one definition.
test("Home's count and the overlay read the one waiting definition", () => {
  assert.match(read("lib/needs-you.ts"), /waitingQuestionCounts\(db, tenantId\)/);
  assert.match(read("lib/question-overlay.ts"), /waitingSnapshot\(db, tenantId,/);
  const one = read("lib/questions-waiting.ts");
  assert.equal(one.split(HELD).length - 1, 1); // one statement: the counts and the rows (#804)
});

test("the project page shows the PE's queue", () => {
  assert.match(read("app/hq/projects/[slug]/page.tsx"), /<PeQueuePanel questions=\{peQueue\}/);
});
