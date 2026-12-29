/* eslint-disable @typescript-eslint/no-require-imports */
// Tenant uniqueness (One Source of Truth PR 5 task 9): two concurrent
// first sign-ins for one Clerk user must land on ONE tenant row. The
// provisioning path is atomic by construction — INSERT ... ON CONFLICT
// (clerk_user_id) DO NOTHING, then a deterministic re-read of the
// earliest tenant_id (#513) — and the UNIQUE constraint that makes the
// conflict target real ships as the gated operator script
// scripts/tenant_uniqueness_gate.sql. These source assertions pin the
// contract so a future edit can't quietly reintroduce a
// read-then-insert race.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const tenantTs = fs.readFileSync(path.join(__dirname, "..", "lib", "tenant.ts"), "utf8");
const gateSql = fs.readFileSync(
  path.join(__dirname, "..", "..", "scripts", "tenant_uniqueness_gate.sql"),
  "utf8",
);

test("createTenant inserts with ON CONFLICT DO NOTHING on clerk_user_id", () => {
  const inserts = tenantTs.match(/ON CONFLICT \(clerk_user_id\) DO NOTHING/g) ?? [];
  assert.equal(inserts.length, 2, "both founder and free-tier inserts are conflict-safe");
});

test("the winner is deterministic: earliest tenant_id on re-read", () => {
  assert.match(tenantTs, /ORDER BY tenant_id ASC/);
});

test("the uniqueness gate archives losers before constraining", () => {
  const archiveAt = gateSql.indexOf("tenants_archive");
  const constraintAt = gateSql.indexOf("tenants_clerk_user_id_unique");
  assert.ok(archiveAt >= 0 && constraintAt > archiveAt);
  assert.match(gateSql, /MIN\(tenant_id::text\)/);
});
