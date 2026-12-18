/* eslint-disable @typescript-eslint/no-require-imports */
// Autonomy consent (openspec always-busy-crew, task 8): rules, validation, saving.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, console, Promise, Map, Set, JSON, Number,
    require: (name) => (name === "./settings" ? load("lib/settings.ts") : require(name)),
  });
  return mod;
}

const au = load("lib/autonomy.ts");
const NOW = Date.parse("2026-12-20T12:00:00Z");
const row = (over = {}) => ({
  project: "p", name: "p", consented_at: null, expires_at: null, paused: false,
  notifier_verified_at: null, test_requested_at: null, test_attempted_at: null, ...over,
});
const day = 86400000;

test("consent is off until granted, lasts to its expiry, then asks again", () => {
  assert.equal(au.consentState(row(), NOW), "none");
  const granted = row({
    consented_at: new Date(NOW).toISOString(),
    expires_at: new Date(NOW + 30 * day).toISOString(),
  });
  assert.equal(au.consentState(granted, NOW + 29 * day), "active");
  assert.equal(au.consentState(granted, NOW + 30 * day), "expired");
  assert.equal(au.consentState({ ...granted, paused: true }, NOW), "paused");
  assert.equal(au.consentState({ ...granted, expires_at: null }, NOW), "expired");
});

test("the consent text states scope and duration", () => {
  assert.match(au.CONSENT_LINE.active, /low and medium risk changes in this project/);
  assert.match(au.CONSENT_LINE.active, /30 days/);
  assert.match(au.CONSENT_LINE.none, /never merges/);
});

test("a test is pending from the request until it is attempted", () => {
  assert.equal(au.testPending(row()), false);
  assert.equal(au.testPending(row({ test_requested_at: "2026-12-20T12:00:00Z" })), true);
  assert.equal(
    au.testPending(row({ test_requested_at: "2026-12-20T12:00:00Z", test_attempted_at: "2026-12-20T12:05:00Z" })),
    false,
  );
});

test("only known actions on a named project are accepted", () => {
  assert.deepEqual({ ...au.parseAutonomyInput({ project: "p", action: "grant" }) }, { project: "p", action: "grant" });
  for (const bad of [null, {}, { project: "p" }, { action: "grant" }, { project: "p", action: "merge" }, { project: " ", action: "grant" }]) {
    assert.equal(au.parseAutonomyInput(bad), null, JSON.stringify(bad));
  }
});

function fakeDb(updated) {
  const calls = [];
  const db = (strings, ...values) => {
    const text = strings.join("?");
    calls.push({ text, values });
    if (text.includes("UPDATE tenant_projects")) return Promise.resolve(updated ? [{ name: "Demo" }] : []);
    if (text.includes("INSERT INTO project_settings (")) return Promise.resolve([{ version: 1 }]);
    return Promise.resolve([]);
  };
  return { db, calls };
}

test("saving is scoped to the tenant and project, and consent changes are recorded", async () => {
  for (const action of ["grant", "withdraw", "pause", "resume"]) {
    const { db, calls } = fakeDb(true);
    assert.equal(await au.saveAutonomy(db, "t1", { project: "p", action }, "user_1"), true, action);
    const update = calls.find((c) => c.text.includes("UPDATE tenant_projects"));
    assert.match(update.text, /tenant_id = \?/);
    assert.match(update.text, /project = \?/);
    assert.ok(update.values.includes("t1") && update.values.includes("p"));
    const insert = calls.find((c) => c.text.includes("INSERT INTO activity_log"));
    assert.ok(insert, action + " is recorded");
    const payload = JSON.parse(insert.values.find((v) => typeof v === "string" && v.startsWith("{")));
    assert.equal(payload.action, action);
    assert.equal(payload.by, "user_1");
    // project-settings D4: the consent change is written to the settings too.
    const settings = calls.find((c) => c.text.includes("INSERT INTO project_settings ("));
    assert.ok(settings, action + " writes the settings");
    assert.ok(settings.values.includes("t1") && settings.values.includes("Demo") && settings.values.includes("user_1"));
  }
});

test("granting sets a 30-day expiry and clears a pause; pausing needs consent first", async () => {
  const g = fakeDb(true);
  await au.saveAutonomy(g.db, "t1", { project: "p", action: "grant" }, null);
  const grant = g.calls.find((c) => c.text.includes("UPDATE")).text;
  assert.match(grant, /autonomy_consented_at/);
  assert.match(grant, /autonomy_expires_at/);
  assert.match(grant, /'autonomy_paused', false/);
  assert.ok(g.calls.find((c) => c.text.includes("UPDATE")).values.includes(30));
  const p = fakeDb(true);
  await au.saveAutonomy(p.db, "t1", { project: "p", action: "pause" }, null);
  assert.match(p.calls.find((c) => c.text.includes("UPDATE")).text, /autonomy_consented_at' IS NOT NULL/);
});

test("a test request is not a consent change and a missing project records nothing", async () => {
  const t = fakeDb(true);
  assert.equal(await au.saveAutonomy(t.db, "t1", { project: "p", action: "test_notifier" }, "u"), true);
  assert.match(t.calls[0].text, /notifier_test_requested_at/);
  assert.ok(!t.calls.some((c) => c.text.includes("INSERT INTO activity_log")));
  const none = fakeDb(false);
  assert.equal(await au.saveAutonomy(none.db, "t1", { project: "x", action: "grant" }, "u"), false);
  assert.ok(!none.calls.some((c) => c.text.includes("INSERT INTO activity_log")));
});

test("lifting a freeze clears it, only where it is set, and is recorded as a consent change", async () => {
  const parsed = au.parseAutonomyInput({ project: "p", action: "lift_freeze" });
  assert.equal(parsed.action, "lift_freeze");
  assert.equal(parsed.project, "p");
  const l = fakeDb(true);
  assert.equal(await au.saveAutonomy(l.db, "t1", { project: "p", action: "lift_freeze" }, "u"), true);
  const upd = l.calls.find((c) => c.text.includes("UPDATE")).text;
  assert.match(upd, /autonomy_frozen_at/);
  assert.match(upd, /autonomy_frozen_at' IS NOT NULL/);
  assert.match(upd, /tenant_id = /);
  assert.ok(l.calls.some((c) => c.text.includes("INSERT INTO activity_log")));
  assert.ok(!l.calls.some((c) => c.text.includes("project_settings")), "a freeze is not a setting");
  const none = fakeDb(false);
  assert.equal(await au.saveAutonomy(none.db, "t1", { project: "p", action: "lift_freeze" }, "u"), false);
});
