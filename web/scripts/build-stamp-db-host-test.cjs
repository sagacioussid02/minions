/* eslint-disable @typescript-eslint/no-require-imports */
// Footer stamp attribution: the stamp must also name the serving
// Vercel deployment and the HOST label only of the database the
// server's DB client resolved (MINIONS_DATABASE_URL ?? DATABASE_URL,
// as in lib/db.ts). The connection string itself — username, password,
// port, database name, query — must never reach the label, and a
// missing/malformed URL must degrade to "db unknown", never throw.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, env) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    console,
    URL,
    process: { env },
    require,
  });
  return mod;
}

// Distinctive fake credentials: if any of these strings appears in a
// label, the label leaked credential material.
const FAKE_USER = "stamp_user_xyz";
const FAKE_PASS = "stamp_pass_s3cr3t_do_not_leak";
const FAKE_HOST = "ep-fake-endpoint-a1b2c3.aws.neon.tech";
const FAKE_URL = `postgres://${FAKE_USER}:${FAKE_PASS}@${FAKE_HOST}:5432/somedb?sslmode=require`;

test("dbHostLabel returns the host segment only — no credentials leak", () => {
  const bi = load("lib/build-info.ts", {});
  const label = bi.dbHostLabel(FAKE_URL);
  assert.equal(label, FAKE_HOST);
  assert.ok(label.includes(FAKE_HOST));
  assert.ok(!label.includes(FAKE_PASS), "label must not contain the password");
  assert.ok(!label.includes(FAKE_USER), "label must not contain the username");
  assert.ok(!label.includes(FAKE_URL), "label must not contain the raw URL");
  assert.ok(!label.includes("somedb"), "label must not contain the database name");
  assert.ok(!label.includes("5432"), "label must not contain the port");
  assert.ok(!label.includes("sslmode"), "label must not contain query params");
});

test("dbHostLabel degrades to 'db unknown' and never throws", () => {
  const bi = load("lib/build-info.ts", {});
  assert.equal(bi.dbHostLabel(undefined), "db unknown");
  assert.equal(bi.dbHostLabel(null), "db unknown");
  assert.equal(bi.dbHostLabel(""), "db unknown");
  assert.equal(bi.dbHostLabel("not a url at all"), "db unknown");
  assert.equal(bi.dbHostLabel("postgres://"), "db unknown");
  // A malformed value must never be echoed back as the label.
  const malformed = `:://${FAKE_USER}:${FAKE_PASS}@`;
  assert.equal(bi.dbHostLabel(malformed), "db unknown");
  assert.ok(!bi.dbHostLabel(malformed).includes(FAKE_PASS));
});

test("servingDbHostLabel resolves MINIONS_DATABASE_URL before DATABASE_URL (as lib/db.ts does)", () => {
  const env = {
    MINIONS_DATABASE_URL: FAKE_URL,
    DATABASE_URL: "postgres://other_user:other_pass@ep-other-host.aws.neon.tech/otherdb",
  };
  const bi = load("lib/build-info.ts", env);
  const label = bi.servingDbHostLabel();
  assert.equal(label, FAKE_HOST);
  assert.ok(!label.includes(FAKE_PASS));
  assert.ok(!label.includes(FAKE_USER));
  // DATABASE_URL alone is honoured when MINIONS_DATABASE_URL is unset.
  const bi2 = load("lib/build-info.ts", { DATABASE_URL: FAKE_URL });
  assert.equal(bi2.servingDbHostLabel(), FAKE_HOST);
  // Neither set: honest fallback.
  const bi3 = load("lib/build-info.ts", {});
  assert.equal(bi3.servingDbHostLabel(), "db unknown");
});

test("buildInfo carries the deployment ID and the full stamp appends both new fields", () => {
  const env = {
    VERCEL_GIT_COMMIT_SHA: "abcdef1234567890",
    MINIONS_BUILD_TIME: "2026-12-26T00:00:00.000Z",
    VERCEL_ENV: "production",
    VERCEL_DEPLOYMENT_ID: "dpl_FakeDeployment123",
    MINIONS_DATABASE_URL: FAKE_URL,
  };
  const bi = load("lib/build-info.ts", env);
  const info = bi.buildInfo();
  assert.equal(info.deploymentId, "dpl_FakeDeployment123");
  assert.equal(info.dbHost, FAKE_HOST);
  const label = bi.buildStampLabel(info);
  // Existing fields and format are preserved at the front, so parsing
  // of the build sha still matches.
  assert.ok(
    label.startsWith("build abcdef1 · 2026-12-26T00:00:00.000Z · production"),
    `stamp prefix changed: ${label}`,
  );
  assert.equal(
    label,
    `build abcdef1 · 2026-12-26T00:00:00.000Z · production · dpl dpl_FakeDeployment123 · db ${FAKE_HOST}`,
  );
  assert.ok(!label.includes(FAKE_PASS));
  assert.ok(!label.includes(FAKE_USER));
  assert.ok(!label.includes(FAKE_URL));
});

test("buildInfo falls back gracefully outside Vercel with no DB configured", () => {
  const bi = load("lib/build-info.ts", {});
  const info = bi.buildInfo();
  assert.equal(info.deploymentId, "local");
  assert.equal(info.dbHost, "db unknown");
  assert.equal(bi.buildStampLabel(info), "build local · local · dpl local · db db unknown");
});
