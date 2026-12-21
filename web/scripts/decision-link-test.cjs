/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #410: activity, evidence and the Home headline linked to /decision/<id>,
// a route that never existed. They point at /hq/decisions/<id> now.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

test("no link points at the old /decision/ route", () => {
  for (const f of ["lib/activity-renderer.ts", "lib/evidence.ts", "components/river/River.tsx"]) {
    assert.doesNotMatch(read(f), /["`']\/decision\//, f);
    assert.match(read(f), /\/hq\/decisions\/\$\{/, f);
  }
});

test("the decision page exists, is tenant-scoped, and handles an unknown id", () => {
  const page = read("app/hq/decisions/[id]/page.tsx");
  assert.match(page, /tenant_id = \$\{tenant\.tenant_id\}::uuid AND id = /);
  assert.match(page, /UUID\.test\(id\)/);
  assert.match(page, /No decision found/);
  assert.doesNotMatch(page, /<header/);
});

test("the digest does not claim there were never failures", () => {
  assert.match(read("components/home/AwayDigest.tsx"), /empty="No new failures"/);
});
