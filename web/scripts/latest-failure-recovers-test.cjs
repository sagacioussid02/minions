/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #415: Home's "Latest failure" kept a job failure after a later job of
// the same kind and project had succeeded. The query now drops it (the SQL
// itself was run read-only against the real schema when this was written).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const src = fs.readFileSync(path.join(__dirname, "..", "lib/needs-you.ts"), "utf8");

test("a job failure is dropped once a later job of that kind and project succeeded", () => {
  const clause = src.slice(src.indexOf("#415"), src.indexOf("#312: a proposal"));
  assert.match(clause, /al\.event IN \('job_dead', 'job_retrying'\)/);
  assert.match(clause, /s\.kind = al\.payload->>'kind'/);
  assert.match(clause, /s\.project IS NOT DISTINCT FROM al\.project/);
  assert.match(clause, /s\.status = 'succeeded'/);
  assert.match(clause, /s\.finished_at > al\.ts/);
});

test("the recovery check reads only this tenant's jobs", () => {
  const clause = src.slice(src.indexOf("#415"), src.indexOf("#312: a proposal"));
  assert.match(clause, /s\.tenant_id = \$\{tenantId\}::uuid/);
});

test("failures that are not job failures are untouched by the recovery rule", () => {
  const clause = src.slice(src.indexOf("#415"), src.indexOf("#312: a proposal"));
  assert.doesNotMatch(clause, /crew_failed|notification_failed|ritual_missed/);
});
