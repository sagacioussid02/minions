/* eslint-disable @typescript-eslint/no-require-imports */
// #534 r6 (Dot's HOLD): the Python Postgres store's transition_lifecycle
// UPDATE failed on a real database before any write — its
// "(%s IS NULL OR pr_url = %s)" shape left a parameter with no type
// context (42P18) — and the helper swallowed the exception, so
// production could strand every lifecycle while file-store tests
// stayed green. This test extracts the exact UPDATE from
// src/minions/dossiers/store_postgres.py and runs it on PGlite against
// the real 0007 schema: a matched receipt transitions, a wrong PR/URL
// refuses, a stale lifecycle refuses, and a legacy NULL-URL record
// binds exactly.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const ROOT = path.join(__dirname, "..", "..");
const ID = "22222222-2222-2222-2222-222222222222";
const URL = "https://github.test/pr/7";
const STAMP = "2026-12-08T12:00:00.000Z";
const MERGED_AT = "2026-12-08T12:05:00.000Z";

function extractTransitionSql() {
  const py = fs.readFileSync(
    path.join(ROOT, "src/minions/dossiers/store_postgres.py"),
    "utf8",
  );
  const start = py.indexOf("def transition_lifecycle");
  assert.ok(start >= 0, "transition_lifecycle not found in store_postgres.py");
  // Skip the docstring: the SQL is the next triple-quoted block.
  const docEnd = py.indexOf('"""', py.indexOf('"""', start) + 3) + 3;
  const s1 = py.indexOf('"""', docEnd);
  const s2 = py.indexOf('"""', s1 + 3);
  assert.ok(s1 >= 0 && s2 > s1, "transition SQL block not found");
  let n = 0;
  return py.slice(s1 + 3, s2).replace(/%s/g, () => `$${++n}`);
}

async function makeDb(t) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite unavailable");
    return null;
  }
  const db = new PGlite();
  await db.exec(
    fs.readFileSync(
      path.join(ROOT, "src/minions/db/migrations/0007_dossier_drafts.sql"),
      "utf8",
    ),
  );
  return db;
}

async function seed(db, { prUrl = URL, prNumber = 7, status = "pr_open", stamp = STAMP } = {}) {
  await db.query("DELETE FROM dossier_drafts");
  const payload = {
    id: ID,
    project: "demo",
    commit_sha: "abc1234",
    status,
    generated_at: STAMP,
    pr_url: prUrl,
    pr_number: prNumber,
    merged_at: null,
    gh_pr_state: "merged",
    last_synced_at: stamp,
    pr_title: "Project dossier for demo",
    markdown: "# Purpose\n",
    sections_present: [],
  };
  await db.query(
    "INSERT INTO dossier_drafts (id, project, commit_sha, status, generated_at, pr_url, pr_number, merged_at, payload)" +
      " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
    [ID, "demo", "abc1234", status, STAMP, prUrl, prNumber, null, JSON.stringify(payload)],
  );
}

// Bind in the Python tuple's order: status, merged_at, payload patch
// (status only), merged_at ISO twice (the payload first-wins CASE,
// #534 r7), id, project, pr_number, pr_url, gh_pr_state, status.
async function transition(db, { prUrl = URL, prNumber = 7, mergedAt = MERGED_AT } = {}) {
  const patch = JSON.stringify({ status: "merged" });
  const res = await db.query(extractTransitionSql(), [
    "merged",
    mergedAt,
    patch,
    mergedAt,
    mergedAt,
    ID,
    "demo",
    prNumber,
    prUrl,
    "merged",
    "merged",
  ]);
  return res.affectedRows;
}

async function stored(db) {
  const rows = (await db.query("SELECT status, merged_at, payload FROM dossier_drafts WHERE id = $1", [ID])).rows;
  return rows[0];
}

test("transition_lifecycle SQL: a matched receipt transitions (#534 r6)", async (t) => {
  const db = await makeDb(t);
  if (!db) return;
  await seed(db);
  assert.equal(await transition(db), 1);
  const row = await stored(db);
  assert.equal(row.status, "merged");
  assert.equal(new Date(row.merged_at).toISOString(), MERGED_AT);
  assert.equal(row.payload.status, "merged");
  assert.equal(row.payload.gh_pr_state, "merged");
  assert.equal(row.payload.last_synced_at, STAMP);
  // Idempotent: already at the target status, the write still lands.
  assert.equal(await transition(db), 1);
});

test("transition_lifecycle SQL: merged_at is first-wins on a repeat transition (#534 r7)", async (t) => {
  const db = await makeDb(t);
  if (!db) return;
  await seed(db);
  assert.equal(await transition(db), 1);
  // The idempotent retry after a lost settle carries its own pass
  // time; the first recorded merge time must hold in both the column
  // and the payload (r6 rewrote it: COALESCE(new, merged_at) in the
  // column and the patch's merged_at in the payload).
  const later = "2026-12-08T13:05:00.000Z";
  assert.equal(await transition(db, { mergedAt: later }), 1);
  const row = await stored(db);
  assert.equal(new Date(row.merged_at).toISOString(), MERGED_AT);
  assert.equal(row.payload.merged_at, MERGED_AT);
});

test("transition_lifecycle SQL: a legacy NULL-URL record binds exactly (#534 r6)", async (t) => {
  const db = await makeDb(t);
  if (!db) return;
  await seed(db, { prUrl: null });
  // The r5 SQL died here with 42P18 before any write.
  assert.equal(await transition(db, { prUrl: null }), 1);
  assert.equal((await stored(db)).status, "merged");
  // And a NULL binding does not match a record that carries a URL.
  await seed(db, { prUrl: URL });
  assert.equal(await transition(db, { prUrl: null }), 0);
  assert.equal((await stored(db)).status, "pr_open");
});

test("transition_lifecycle SQL: wrong PR number or URL refuses (#534 r6)", async (t) => {
  const db = await makeDb(t);
  if (!db) return;
  await seed(db);
  assert.equal(await transition(db, { prNumber: 8 }), 0);
  assert.equal(await transition(db, { prUrl: "https://github.test/pr/8" }), 0);
  const row = await stored(db);
  assert.equal(row.status, "pr_open");
  assert.equal(row.merged_at, null);
});

test("transition_lifecycle SQL: a stale lifecycle or bare claim refuses (#534 r6)", async (t) => {
  const db = await makeDb(t);
  if (!db) return;
  // Settled by another path: not pr_open and not the target status.
  await seed(db, { status: "kept" });
  assert.equal(await transition(db), 0);
  assert.equal((await stored(db)).status, "kept");
  // A terminal state with no observation stamp is a claim, not a receipt.
  await seed(db, { stamp: null });
  assert.equal(await transition(db), 0);
  assert.equal((await stored(db)).status, "pr_open");
});
