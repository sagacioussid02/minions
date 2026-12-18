/* eslint-disable @typescript-eslint/no-require-imports */
// project-settings (web): derived settings match the backfill, consent writes
// go through the settings with compare-and-set and history, and the readers
// prefer a saved row over the manifest.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(WEB, file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    JSON,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const st = load("lib/settings.ts");
const NOW = Date.parse("2026-12-17T12:00:00Z");
const day = 86_400_000;
const plain = (v) => JSON.parse(JSON.stringify(v));

test("derived settings follow the backfill table", () => {
  const active = {
    autonomy_consented_at: new Date(NOW - day).toISOString(),
    autonomy_expires_at: new Date(NOW + 29 * day).toISOString(),
    autonomy_paused: false,
  };
  assert.equal(st.deriveSettings(active, NOW).permissions.merge, "crew_low_medium");
  assert.equal(st.deriveSettings({}, NOW).permissions.merge, "owner_only");
  assert.equal(st.deriveSettings({ ...active, autonomy_paused: true }, NOW).permissions.merge, "owner_only");
  const expired = { autonomy_consented_at: new Date(NOW - 40 * day).toISOString(), autonomy_expires_at: new Date(NOW - day).toISOString() };
  assert.equal(st.deriveSettings(expired, NOW).permissions.merge, "owner_only");
  const rules = st.deriveSettings({ auto_approve: [{ class: "bug", max_risk: "medium" }], never_auto_approve: [{ class: "billing_change" }] }, NOW);
  assert.deepEqual(plain(rules.permissions.issues), {
    auto_approve: [{ cls: "bug", max_risk: "medium" }],
    never_auto_approve: [{ cls: "billing_change" }],
  });
  assert.equal(rules.permissions.sprint_plans, "owner_approves");
});

test("consent state matches the Python rule", () => {
  const c = { consented_at: new Date(NOW - day).toISOString(), expires_at: new Date(NOW + day).toISOString(), paused: false };
  assert.equal(st.consentState(c, NOW), "active");
  assert.equal(st.consentState({ ...c, paused: true }, NOW), "paused");
  assert.equal(st.consentState(c, NOW + 2 * day), "expired");
  assert.equal(st.consentState(null, NOW), "none");
});

test("granting keeps a crew choice, withdrawing returns merges to the owner", () => {
  const base = st.defaultSettings();
  const granted = st.applyConsent(base, "grant", NOW);
  assert.equal(granted.permissions.merge, "crew_low_medium");
  assert.equal(Date.parse(granted.permissions.consent.expires_at) - NOW, 30 * day);
  const low = st.applyConsent({ ...base, permissions: { ...base.permissions, merge: "crew_low" } }, "grant", NOW);
  assert.equal(low.permissions.merge, "crew_low");
  const paused = st.applyConsent(granted, "pause", NOW);
  assert.equal(paused.permissions.consent.paused, true);
  assert.equal(st.applyConsent(paused, "resume", NOW).permissions.consent.paused, false);
  const withdrawn = st.applyConsent(granted, "withdraw", NOW);
  assert.deepEqual([withdrawn.permissions.merge, withdrawn.permissions.consent], ["owner_only", null]);
  assert.equal(base.permissions.merge, "owner_only", "the input is not mutated");
});

test("the history names each changed path, and a first save records them all", () => {
  const a = st.defaultSettings();
  const b = st.applyConsent(a, "grant", NOW);
  assert.deepEqual([...st.diffSettings(a, b).map((c) => c.path)], ["permissions.merge", "permissions.consent"]);
  assert.equal(st.diffSettings(null, b).length, st.TRACKED_PATHS.length);
  assert.equal(st.diffSettings(b, b).length, 0);
});

test("a save is compare-and-set and refuses a stale version", async () => {
  const calls = [];
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    calls.push({ text, values });
    if (/UPDATE project_settings/.test(text)) return []; // someone else moved the version
    return [{ version: 1 }];
  };
  const next = st.applyConsent(st.defaultSettings(), "grant", NOW);
  const v = await st.saveSettings(db, "tenant-a", "demo", next, 0, st.defaultSettings(), "user-1");
  assert.equal(v, 1);
  assert.match(calls[0].text, /ON CONFLICT DO NOTHING/);
  assert.equal(calls.filter((c) => /project_settings_changes/.test(c.text)).length, st.TRACKED_PATHS.length);
  await assert.rejects(
    st.saveSettings(db, "tenant-a", "demo", next, 3, st.defaultSettings(), "user-1"),
    /changed by someone else/,
  );
  const update = calls.find((c) => /UPDATE project_settings/.test(c.text));
  assert.match(update.text, /AND version = \?/);
});

test("consent readers prefer a saved settings row over the manifest", () => {
  for (const file of ["lib/autonomy.ts", "lib/upcoming.ts"]) {
    const src = fs.readFileSync(path.join(WEB, file), "utf8");
    assert.match(src, /LEFT JOIN project_settings ps/, file);
    assert.match(src, /CASE WHEN ps\.version IS NOT NULL\s+THEN ps\.settings->'permissions'->'consent'->>'consented_at'/, file);
  }
});

test("every consent change is written through the settings", () => {
  const src = fs.readFileSync(path.join(WEB, "lib/autonomy.ts"), "utf8");
  assert.match(src, /await saveConsent\(db, tenantId, name, input\.action, by \?\? "owner"\)/);
});
