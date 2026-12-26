/* eslint-disable @typescript-eslint/no-require-imports */
// project-settings task 7: the Settings section. Input is checked against the
// same choices as the Python model; a change becomes the right settings; the
// route is the owner's, scoped to their project, and compare-and-set.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
const read = (f) => fs.readFileSync(path.join(WEB, f), "utf8");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    JSON,
    require: (name) => (name in imports ? imports[name] : require(require.resolve(name, { paths: [WEB] }))),
  });
  return mod;
}

const settings = load("lib/settings.ts");
const input = load("lib/settings-input.ts", { "./settings": settings });
const schema = JSON.parse(read("lib/generated/project-settings.schema.json"));
const NOW = Date.parse("2026-12-17T12:00:00Z");
const day = 86_400_000;

test("the choices match the schema generated from the Python model", () => {
  const perm = schema.$defs.Permissions.properties;
  assert.deepEqual([...input.MERGE_CHOICES], perm.merge.enum);
  assert.deepEqual([...input.SPRINT_PLAN_CHOICES], perm.sprint_plans.enum);
  assert.deepEqual([...input.RISKS], schema.$defs.AutoApproveIssue.properties.max_risk.enum);
  assert.equal(schema.$defs.Permissions.additionalProperties, false);
});

test("bad input is refused", () => {
  const ok = { project: "demo", version: 1, change: { kind: "merge", merge: "crew_low" } };
  assert.ok(input.parseSettingsRequest(ok));
  for (const bad of [
    null,
    { ...ok, change: { kind: "merge", merge: "crew_all" } },
    { ...ok, change: { kind: "direction", direction: "crew" } },
    { ...ok, version: -1 },
    { ...ok, extra: 1 },
    { ...ok, change: { kind: "issues", auto_approve: [{ cls: "Bug!", max_risk: "low" }], never_auto_approve: [] } },
    { ...ok, change: { kind: "consent", action: "grant_forever" } },
  ]) {
    assert.equal(input.parseSettingsRequest(bad), null, JSON.stringify(bad));
  }
});

test("choosing a crew merge option is the consent; choosing the owner withdraws it", () => {
  const base = settings.defaultSettings();
  const crew = input.applyChange(base, { kind: "merge", merge: "crew_low" }, NOW);
  assert.equal(crew.permissions.merge, "crew_low");
  assert.equal(settings.consentState(crew.permissions.consent, NOW), "active");
  assert.equal(Date.parse(crew.permissions.consent.expires_at) - NOW, 30 * day);

  // Already active consent is kept, not restarted.
  const later = input.applyChange(crew, { kind: "merge", merge: "crew_low_medium" }, NOW + day);
  assert.equal(later.permissions.consent.consented_at, crew.permissions.consent.consented_at);
  assert.equal(later.permissions.merge, "crew_low_medium");

  const owner = input.applyChange(later, { kind: "merge", merge: "owner_only" }, NOW);
  assert.equal(owner.permissions.merge, "owner_only");
  assert.equal(owner.permissions.consent, null);
});

test("renew restarts an expired consent; pause and resume keep the choice", () => {
  const crew = input.applyChange(settings.defaultSettings(), { kind: "merge", merge: "crew_low" }, NOW);
  const renewed = input.applyChange(crew, { kind: "consent", action: "renew" }, NOW + 40 * day);
  assert.equal(settings.consentState(renewed.permissions.consent, NOW + 40 * day), "active");
  assert.equal(renewed.permissions.merge, "crew_low");
  const paused = input.applyChange(crew, { kind: "consent", action: "pause" }, NOW);
  assert.equal(settings.consentState(paused.permissions.consent, NOW), "paused");
  assert.equal(paused.permissions.merge, "crew_low");
});

test("issue rules and sprint plans replace only their own section", () => {
  const base = settings.defaultSettings();
  const rules = input.applyChange(
    base,
    { kind: "issues", auto_approve: [{ cls: "bug", max_risk: "medium" }], never_auto_approve: [{ cls: "billing_change" }] },
    NOW,
  );
  assert.deepEqual(JSON.parse(JSON.stringify(rules.permissions.issues)), {
    auto_approve: [{ cls: "bug", max_risk: "medium" }],
    never_auto_approve: [{ cls: "billing_change" }],
  });
  assert.equal(rules.permissions.merge, "owner_only");
  const plans = input.applyChange(base, { kind: "sprint_plans", sprint_plans: "within_policy" }, NOW);
  assert.equal(plans.permissions.sprint_plans, "within_policy");
  assert.equal(plans.permissions.direction, "owner_approves");
});

test("the route is the signed-in owner's, scoped to their project, validated and compare-and-set", () => {
  const route = read("app/api/settings/route.ts");
  assert.match(route, /getCurrentTenant\(\)/);
  assert.match(route, /resolveProject\(tenant\.tenant_id, input\.project\)/);
  assert.match(route, /parseSettingsRequest/);
  assert.match(route, /loaded\.version !== input\.version/);
  assert.match(route, /status: 409/);
  assert.match(route, /saveSettings\(\s*db, tenant\.tenant_id, project\.name, next, loaded\.version/);
});

test("a founder project with nothing saved shows the founder settings", async () => {
  const db = async (strings) => {
    const text = strings.join("?");
    return /FROM project_settings/.test(text) || /FROM tenant_projects/.test(text) ? [] : [];
  };
  const founder = await settings.loadSettings(db, "t", "demo", { founder: true });
  assert.equal(founder.source, "derived");
  assert.equal(founder.settings.permissions.merge, "crew_low_medium");
  const tenant = await settings.loadSettings(db, "t", "demo", {});
  assert.equal(tenant.settings.permissions.merge, "owner_only");
});

test("the project page shows the Settings section with history and the platform banner", () => {
  const page = read("app/hq/projects/[slug]/page.tsx");
  assert.match(page, /<SettingsSection/);
  assert.match(page, /loadSettingsHistory/);
  assert.match(page, /MINIONS_AUTONOMY/);
  const section = read("components/project/SettingsSection.tsx");
  for (const w of ["WORDS.merge_high_risk", "WORDS.autonomy_off", "WORDS.not_set_up", "Renew: expired"]) {
    assert.ok(section.includes(w), w);
  }
  assert.doesNotMatch(section.replace(/\/\*[\s\S]*?\*\//g, ""), /\bETA\b|estimat/i);
});

test("an onboarding choice gives exactly the settings the Settings section would (onboarding-v2 3)", () => {
  const base = settings.defaultSettings();
  for (const merge of input.MERGE_CHOICES) {
    for (const sprint_plans of input.SPRINT_PLAN_CHOICES) {
      const viaOnboarding = input.applyOnboardingChoice(base, { merge, sprint_plans }, NOW);
      const viaSettings = input.applyChange(
        input.applyChange(base, { kind: "merge", merge }, NOW),
        { kind: "sprint_plans", sprint_plans },
        NOW,
      );
      assert.equal(JSON.stringify(viaOnboarding), JSON.stringify(viaSettings));
    }
  }
  const crew = input.applyOnboardingChoice(base, { merge: "crew_low", sprint_plans: "owner_approves" }, NOW);
  assert.equal(settings.consentState(crew.permissions.consent, NOW), "active");
});

test("onboarding permissions input is validated", () => {
  const ok = { choices: [{ project: "demo", merge: "owner_only", sprint_plans: "owner_approves" }] };
  assert.ok(input.parseOnboardingPermissions(ok));
  for (const bad of [
    null,
    { choices: [] },
    { choices: [{ project: "demo", merge: "crew_all", sprint_plans: "owner_approves" }] },
    { choices: [{ project: "demo", merge: "owner_only", sprint_plans: "owner_approves", direction: "crew" }] },
    { ...ok, extra: true },
  ]) {
    assert.equal(input.parseOnboardingPermissions(bad), null, JSON.stringify(bad));
  }
});

// ten-sprint-plan task 1: the owner's intent.
test("intent: the schema generated from Python has the same limits", () => {
  const intent = schema.$defs.Intent;
  assert.equal(intent.additionalProperties, false);
  assert.equal(intent.properties.vision.maxLength, 600);
  assert.equal(intent.properties.targets.maxItems, 5);
  assert.equal(intent.properties.sprint_goals.maxItems, 4);
  assert.equal(schema.$defs.SprintGoal.properties.text.maxLength, 200);
  assert.equal(schema.$defs.SprintGoal.properties.sprint.minimum, 0);
  for (const p of ["intent.vision", "intent.targets", "intent.sprint_goals"]) assert.ok(settings.TRACKED_PATHS.includes(p), p);
  const words = JSON.parse(read("lib/generated/project-settings-wording.json"));
  assert.equal(words.goal_source.owner, "Set by you");
  assert.equal(words.intent.no_dates, "Name sprints, not dates.");
});

test("intent: no field holds a date (the cases tests/test_settings_intent.py refuses)", () => {
  for (const text of ["Launch by March", "100 users in 3 weeks", "Ship billing 2027-01-05", "Beta in Q1 2027", "Demo Jan 5"]) {
    assert.ok(input.hasDate(text), text);
  }
  for (const text of ["Ship billing", "Sprint 3: onboarding", "10 paying teams", "March of the penguins theme"]) {
    assert.equal(input.hasDate(text), false, text);
  }
  const ok = {
    project: "demo",
    version: 1,
    change: { kind: "intent", vision: "A calm inbox", targets: ["Ten teams"], sprint_goals: [{ sprint: 3, text: "Billing" }] },
  };
  assert.ok(input.parseSettingsRequest(ok));
  for (const change of [
    { ...ok.change, vision: "Live by March" },
    { ...ok.change, targets: ["a", "b", "c", "d", "e", "f"] },
    { ...ok.change, sprint_goals: [{ sprint: 3, text: "a" }, { sprint: 3, text: "b" }] },
    { ...ok.change, sprint_goals: [{ sprint: -1, text: "a" }] },
    { ...ok.change, sprint_goals: [{ sprint: 2, text: "  " }] },
    { ...ok.change, mood: "x" },
  ]) {
    assert.equal(input.parseSettingsRequest({ ...ok, change }), null, JSON.stringify(change));
  }
});

test("intent: saved sorted, nothing else touched, and the window is the next 4 sprints", () => {
  const base = settings.defaultSettings();
  const change = {
    kind: "intent",
    vision: "v",
    targets: [],
    sprint_goals: [{ sprint: 5, text: "b" }, { sprint: 4, text: "a" }],
  };
  const next = input.applyChange(base, change, NOW);
  assert.equal(next.intent.sprint_goals.map((g) => g.sprint).join(","), "4,5");
  assert.equal(JSON.stringify(next.permissions), JSON.stringify(base.permissions));
  assert.equal(
    settings.diffSettings(base, next).map((c) => c.path).join(","),
    "intent.vision,intent.sprint_goals",
  );
  // A project's first sprint is 0 (the sprint counter starts there).
  assert.equal(settings.goalsWindow(null).join(","), "0,1,2,3");
  assert.equal(settings.goalsWindow(0).join(","), "1,2,3,4");
  assert.equal(settings.goalsWindow(3).join(","), "4,5,6,7");
  assert.equal(input.goalsOutsideWindow(change, settings.goalsWindow(3)).join(","), "");
  assert.equal(input.goalsOutsideWindow(change, settings.goalsWindow(4)).join(","), "4");
});

test("intent: older rows read as no intent; a stored one survives normalize", () => {
  assert.equal(settings.normalize({ permissions: { merge: "crew_low" } }).intent.sprint_goals.length, 0);
  const stored = { permissions: { merge: "owner_only" }, intent: { vision: "v", targets: ["t"], sprint_goals: [{ sprint: 2, text: "g" }] } };
  const n = settings.normalize(stored);
  assert.equal(n.intent.vision, "v");
  assert.equal(n.intent.sprint_goals[0].text, "g");
});

test("the settings route checks goals against the project's sprints", () => {
  const route = read("app/api/settings/route.ts");
  assert.match(route, /input\.change\.kind === "intent"/);
  assert.match(route, /goalsOutsideWindow/);
  assert.match(read("lib/settings.ts"), /MAX\(sprint_number\) AS n FROM decisions\s+WHERE tenant_id = \$\{tenantId\}::uuid AND project = \$\{name\}/);
});

// team-presets task 1: the team.
test("team: the schema generated from Python has the same limits and paths", () => {
  const team = schema.$defs.TeamSettings;
  assert.equal(team.additionalProperties, false);
  assert.deepEqual([...team.properties.preset.enum], ["lean", "full"]);
  assert.equal(team.properties.engineers.minimum, 1);
  assert.equal(team.properties.engineers.maximum, 5);
  assert.equal(
    [...settings.TRACKED_PATHS].slice(-5).join(","),
    "team.preset,team.engineers,team.manager,team.security,team.ui_healthchecker",
  );
  const presets = JSON.parse(read("lib/generated/team-presets.json"));
  assert.equal(presets.presets.lean.engineers, 2);
  assert.equal(presets.presets.full.manager, true);
});

test("team: a stored team is read back, an unreadable one is not chosen", () => {
  assert.equal(settings.defaultSettings().team, null);
  assert.equal(settings.normalize({}).team, null);
  const lean = { preset: "lean", engineers: 2, manager: false, security: true, ui_healthchecker: false };
  assert.equal(JSON.stringify(settings.normalize({ team: lean }).team), JSON.stringify(lean));
  assert.equal(settings.normalize({ team: { ...lean, engineers: 9 } }).team, null);
  assert.equal(settings.normalize({ team: { ...lean, preset: "huge" } }).team, null);
  const withPerms = settings.normalize({ permissions: { merge: "crew_low" }, team: lean });
  assert.equal(withPerms.team.preset, "lean");
});

test("team: the change is checked and becomes the stored team", () => {
  const change = { kind: "team", preset: "full", engineers: 4, manager: true, security: false, ui_healthchecker: true };
  assert.ok(input.parseSettingsRequest({ project: "demo", version: 1, change }));
  for (const bad of [
    { ...change, engineers: 0 },
    { ...change, engineers: 6 },
    { ...change, preset: "custom" },
    { ...change, qa: false },
  ]) {
    assert.equal(input.parseSettingsRequest({ project: "demo", version: 1, change: bad }), null, JSON.stringify(bad));
  }
  const next = input.applyChange(settings.defaultSettings(), change, 0);
  assert.equal(next.team.engineers, 4);
  assert.equal(next.team.preset, "full");
  const diff = settings.diffSettings(settings.defaultSettings(), next).map((d) => d.path);
  assert.equal(diff.join(","), "team.preset,team.engineers,team.manager,team.security,team.ui_healthchecker");
});

// delivery-floor task 8 (D9): the planning cadence.
test("cadence: the schema generated from Python has the same bounds and path", () => {
  const prop = schema.properties.planning_cadence_hours;
  const integer = prop.anyOf.find((o) => o.type === "integer");
  assert.equal(integer.minimum, 1);
  assert.equal(integer.maximum, 720);
  assert.equal(settings.PLANNING_CADENCE_MIN_HOURS, 1);
  assert.equal(settings.PLANNING_CADENCE_MAX_HOURS, 720);
  assert.ok(settings.TRACKED_PATHS.includes("planning_cadence_hours"));
});

test("cadence: a stored cadence is read back, an out-of-bounds one is not", () => {
  assert.equal(settings.defaultSettings().planning_cadence_hours, null);
  assert.equal(settings.normalize({}).planning_cadence_hours, null);
  assert.equal(settings.normalize({ planning_cadence_hours: 72 }).planning_cadence_hours, 72);
  assert.equal(settings.normalize({ planning_cadence_hours: 1 }).planning_cadence_hours, 1);
  assert.equal(settings.normalize({ planning_cadence_hours: 2 }).planning_cadence_hours, 2);
  assert.equal(settings.normalize({ planning_cadence_hours: 24 }).planning_cadence_hours, 24);
  assert.equal(settings.normalize({ planning_cadence_hours: 720 }).planning_cadence_hours, 720);
  for (const bad of [0, -1, 721, 72.5, "weekly", null]) {
    assert.equal(settings.normalize({ planning_cadence_hours: bad }).planning_cadence_hours, null, String(bad));
  }
  // Derived settings carry the manifest's cadence when it is in bounds.
  assert.equal(settings.deriveSettings({ planning_cadence_hours: 120 }, NOW).planning_cadence_hours, 120);
  assert.equal(settings.deriveSettings({ planning_cadence_hours: 1 }, NOW).planning_cadence_hours, 1);
  assert.equal(settings.deriveSettings({ planning_cadence_hours: 2 }, NOW).planning_cadence_hours, 2);
  assert.equal(settings.deriveSettings({}, NOW).planning_cadence_hours, null);
});

test("cadence: the change is checked and becomes the stored cadence", () => {
  const change = { kind: "planning_cadence", planning_cadence_hours: 72 };
  assert.ok(input.parseSettingsRequest({ project: "demo", version: 1, change }));
  for (const bad of [
    { ...change, planning_cadence_hours: 0 },
    { ...change, planning_cadence_hours: 721 },
    { ...change, planning_cadence_hours: 72.5 },
    { ...change, planning_cadence_hours: "72" },
    { ...change, extra: 1 },
  ]) {
    assert.equal(input.parseSettingsRequest({ project: "demo", version: 1, change: bad }), null, JSON.stringify(bad));
  }
  const base = settings.defaultSettings();
  const next = input.applyChange(base, change, NOW);
  assert.equal(next.planning_cadence_hours, 72);
  assert.equal(next.permissions.merge, "owner_only");
  const diff = settings.diffSettings(base, next).map((d) => d.path);
  assert.equal(diff.join(","), "planning_cadence_hours");
});

test("cadence: the project page control renders and posts the change kind", () => {
  const section = read("components/project/SettingsSection.tsx");
  assert.match(section, /Planning cadence/);
  assert.match(section, /sets the sprint window/);
  assert.match(section, /kind: "planning_cadence", planning_cadence_hours: Number\(cadence\)/);
});
