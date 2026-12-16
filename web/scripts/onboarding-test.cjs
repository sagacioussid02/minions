/* eslint-disable @typescript-eslint/no-require-imports */
// Onboarding never regresses (#392): the GitHub App Setup URL fires on
// every installation update, so an onboarded tenant who adds a repo to
// the installation lands back on /onboard. Recording that visit reset a
// `complete` tenant to "repos", the HQ gate then redirected every page
// into a wizard that counted their existing project against the plan cap
// — an unwinnable lockout. These tests pin the monotonic-step rule and
// the SQL guard that enforces it for every caller.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const dbCalls = [];
const recordingSql = async (strings, ...values) => {
  dbCalls.push({ text: strings.join("?"), values });
  return [];
};
const onboarding = load("lib/onboarding.ts", { "./db": { sql: () => recordingSql } });

test("furthestStep only moves forward", () => {
  assert.equal(onboarding.furthestStep("repos", "manifest"), "manifest");
  assert.equal(onboarding.furthestStep("manifest", "dossier"), "dossier");
  assert.equal(onboarding.furthestStep("dossier", "complete"), "complete");
  assert.equal(onboarding.furthestStep("repos", "repos"), "repos");
});

test("furthestStep never sends a tenant backwards (#392)", () => {
  // The exact lockout: a complete tenant recorded as returning to "repos".
  assert.equal(onboarding.furthestStep("complete", "repos"), "complete");
  assert.equal(onboarding.furthestStep("complete", "manifest"), "complete");
  assert.equal(onboarding.furthestStep("complete", "dossier"), "complete");
  assert.equal(onboarding.furthestStep("dossier", "repos"), "dossier");
  assert.equal(onboarding.furthestStep("manifest", "repos"), "manifest");
});

test("saveOnboardingStep writes a monotonic upsert, payload still merging", async () => {
  dbCalls.length = 0;
  await onboarding.saveOnboardingStep("tenant-1", "repos", { installation_id: 42 });
  assert.equal(dbCalls.length, 1);
  const { text, values } = dbCalls[0];
  // The step update is guarded by rank comparison, not a blind overwrite.
  assert.match(text, /CASE EXCLUDED\.step/);
  assert.match(text, /CASE tenant_onboarding\.step/);
  assert.match(text, /ELSE tenant_onboarding\.step/);
  assert.doesNotMatch(text, /step = EXCLUDED\.step,/);
  // Payload merges so the installation id is still recorded.
  assert.match(text, /payload = tenant_onboarding\.payload \|\| EXCLUDED\.payload/);
  assert.deepEqual(values, ["tenant-1", "repos", JSON.stringify({ installation_id: 42 })]);
});

test("the /onboard Setup-URL return sends complete tenants back to HQ", () => {
  const page = fs.readFileSync(
    path.join(__dirname, "..", "app/onboard/page.tsx"),
    "utf8",
  );
  assert.match(page, /step === "complete" \? "\/hq" : "\/onboard"/);
});
