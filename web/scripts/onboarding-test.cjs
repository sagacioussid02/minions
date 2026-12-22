/* eslint-disable @typescript-eslint/no-require-imports */
// Onboarding never regresses (#392): the GitHub App Setup URL fires on
// every installation update, so an onboarded tenant who adds a repo to
// the installation lands back on /onboard. Recording that visit reset a
// `complete` tenant to "repos", the HQ gate then redirected every page
// into a wizard that counted their existing project against the plan cap
// — an unwinnable lockout. These tests pin the monotonic-step rule and
// the SQL guard that enforces it for every caller.
//
// onboarding-v2 task 1: the new steps and ranks, legacy rows, resume with
// saved answers, and back navigation that never moves progress back.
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
    JSON,
    Object,
    String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}
const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

const dbCalls = [];
const recordingSql = async (strings, ...values) => {
  dbCalls.push({ text: strings.join("?"), values });
  return [];
};
const onboarding = load("lib/onboarding.ts", { "./db": { sql: () => recordingSql }, "./writer-stamp": { writerStamp: () => ({ writer_fleet: "web", writer_commit: "test-commit", writer_db: "test-endpoint/test-db" }) }, });

test("the steps in order, each with its fixed rank", () => {
  assert.deepEqual(
    [...onboarding.ONBOARDING_STEPS],
    ["repos", "projects", "storage", "team", "permissions", "about"],
  );
  const ranks = onboarding.ONBOARDING_STEPS.map((s) => onboarding.STEP_RANK[s]);
  assert.equal(ranks.join(","), [...ranks].sort((a, b) => a - b).join(","));
  assert.ok(onboarding.STEP_RANK.complete > onboarding.STEP_RANK.about);
});

test("rows written before v2 keep their place", () => {
  assert.equal(onboarding.normalizeStep("manifest"), "projects");
  assert.equal(onboarding.normalizeStep("dossier"), "about");
  assert.equal(onboarding.normalizeStep("complete"), "complete");
  assert.equal(onboarding.normalizeStep("nonsense"), "repos");
  assert.equal(onboarding.SQL_RANKS.manifest, onboarding.STEP_RANK.projects);
  assert.equal(onboarding.SQL_RANKS.dossier, onboarding.STEP_RANK.about);
});

test("furthestStep only moves forward", () => {
  assert.equal(onboarding.furthestStep("repos", "projects"), "projects");
  assert.equal(onboarding.furthestStep("projects", "about"), "about");
  assert.equal(onboarding.furthestStep("about", "complete"), "complete");
  assert.equal(onboarding.furthestStep("repos", "repos"), "repos");
});

test("furthestStep never sends a tenant backwards (#392)", () => {
  // The exact lockout: a complete tenant recorded as returning to "repos".
  for (const s of onboarding.ONBOARDING_STEPS) {
    assert.equal(onboarding.furthestStep("complete", s), "complete");
  }
  assert.equal(onboarding.furthestStep("about", "repos"), "about");
  assert.equal(onboarding.furthestStep("projects", "repos"), "projects");
});

test("nextStep skips steps not shown yet", () => {
  assert.equal(onboarding.nextStep("repos"), "projects");
  assert.equal(onboarding.nextStep("projects"), "storage");
  // team is on since team-presets task 6.
  assert.equal(onboarding.nextStep("storage"), "team");
  assert.equal(onboarding.nextStep("team"), "permissions");
  assert.equal(onboarding.nextStep("permissions"), "about");
  assert.equal(onboarding.nextStep("about"), "complete");
});

test("an earlier step can be viewed; a later or hidden one cannot", () => {
  assert.equal(onboarding.viewStep("about", "projects"), "projects");
  assert.equal(onboarding.viewStep("about", "repos"), "repos");
  assert.equal(onboarding.viewStep("projects", "about"), "projects");
  assert.equal(onboarding.viewStep("about", "team"), "team");
  assert.equal(onboarding.viewStep("storage", "team"), "storage");
  assert.equal(onboarding.viewStep("about", undefined), "about");
  assert.equal(onboarding.viewStep("complete", "repos"), "complete");
});

test("saved answers are read per project and step", () => {
  const payload = { projects: { a: { projects: { name: "A" } }, b: { about: { purpose: "x" } } } };
  assert.equal(onboarding.projectAnswers(payload, "a", "projects").name, "A");
  assert.equal(onboarding.projectAnswers(payload, "a", "about"), undefined);
  assert.equal(onboarding.projectAnswers({}, "a", "projects"), undefined);
});

test("saveOnboardingStep writes a monotonic upsert ranked by the same table", async () => {
  dbCalls.length = 0;
  await onboarding.saveOnboardingStep("tenant-1", "repos", { installation_id: 42 });
  assert.equal(dbCalls.length, 1);
  const { text, values } = dbCalls[0];
  // The step update is guarded by rank comparison, not a blind overwrite.
  assert.match(text, /::jsonb ->> EXCLUDED\.step/);
  assert.match(text, /::jsonb ->> tenant_onboarding\.step/);
  assert.match(text, /ELSE tenant_onboarding\.step/);
  assert.doesNotMatch(text, /step = EXCLUDED\.step,/);
  // Payload merges so the installation id is still recorded.
  assert.match(text, /payload = tenant_onboarding\.payload \|\| EXCLUDED\.payload/);
  assert.equal(values[0], "tenant-1");
  assert.equal(values[1], "repos");
  assert.equal(values[2], JSON.stringify({ installation_id: 42 }));
  // The write carries the writer stamp (PR 5 task 10).
  assert.equal(values[3], "web");
  assert.equal(typeof values[4], "string");
  assert.equal(typeof values[5], "string");
  // The rank table the SQL reads is SQL_RANKS, legacy names included.
  assert.equal(values[6], JSON.stringify(onboarding.SQL_RANKS));
});

test("saveProjectAnswers writes one project's slice and leaves the others", async () => {
  dbCalls.length = 0;
  await onboarding.saveProjectAnswers("tenant-1", "demo", "projects", { name: "Demo" });
  const { text, values } = dbCalls[0];
  assert.match(text, /jsonb_set\(\s*tenant_onboarding\.payload,\s*'\{projects\}'/);
  assert.match(text, /COALESCE\(tenant_onboarding\.payload->'projects'->\?, '\{\}'::jsonb\)\s*\|\| \?::jsonb/);
  assert.doesNotMatch(text, /DO UPDATE SET\s+step/);
  assert.ok(values.includes("demo"));
  assert.ok(values.includes(JSON.stringify({ projects: { name: "Demo" } })));
});

test("routes advance with nextStep and save answers per project", () => {
  assert.match(read("app/api/onboard/repos/route.ts"), /saveOnboardingStep\(tenant\.tenant_id, nextStep\("repos"\)/);
  const projects = read("app/api/onboard/projects/route.ts");
  assert.match(projects, /saveProjectAnswers\(tenant\.tenant_id, project, "projects"/);
  assert.match(projects, /nextStep\("projects"\)/);
  assert.match(read("app/api/onboard/complete/route.ts"), /saveProjectAnswers\(tenant\.tenant_id, a\.project, "about"/);
});

test("the /onboard page resumes at the furthest step with saved answers", () => {
  const page = read("app/onboard/page.tsx");
  // The Setup-URL return sends complete tenants back to HQ.
  assert.match(page, /step === "complete" \? "\/hq" : "\/onboard"/);
  assert.match(page, /viewStep\(furthest, sp\.view\)/);
  assert.match(page, /saved=\{saved<ProjectForm>\("projects"\)\}/);
  assert.match(page, /saved=\{saved<AboutAnswers>\("about"\)\}/);
  // After a submit the owner goes to the furthest step, not the viewed one.
  for (const f of ["components/onboard/StepRepos.tsx", "components/onboard/StepProjects.tsx"]) {
    assert.match(read(f), /router\.push\("\/onboard"\)/);
  }
});

test("storage is an explicit choice saved to the project's settings (onboarding-v2 2)", () => {
  const route = read("app/api/onboard/storage/route.ts");
  assert.match(route, /MODES = new Set<StorageMode>\(\["minions_default"\]\)/);
  assert.match(route, /status: 400/);
  // Only the tenant's own projects; compare-and-set like the Settings section.
  assert.match(route, /listProjects\(tenant\.tenant_id\)/);
  assert.match(route, /saveSettings\(\s*db, tenant\.tenant_id, name, next, loaded\.version/);
  assert.match(route, /saveProjectAnswers\(tenant\.tenant_id, String\(c\.project\), "storage"/);
  assert.match(route, /nextStep\("storage"\)/);
  const step = read("components/onboard/StepStorage.tsx");
  assert.match(step, /WORDS\.storage\.minions_default/);
  assert.match(step, /WORDS\.storage_s3_unavailable/);
  assert.doesNotMatch(step, /\bETA\b|coming soon|estimat/i);
  assert.match(read("components/project/SettingsSection.tsx"), /WORDS\.storage\[loaded\.settings\.storage\.mode\]/);
});

test("permissions are asked per project with Never merge without me pre-selected (onboarding-v2 3)", () => {
  const route = read("app/api/onboard/permissions/route.ts");
  assert.match(route, /parseOnboardingPermissions/);
  assert.match(route, /applyOnboardingChoice\(loaded\.settings, c, Date\.now\(\)\)/);
  assert.match(route, /listProjects\(tenant\.tenant_id\)/);
  assert.match(route, /nextStep\("permissions"\)/);
  const step = read("components/onboard/StepPermissions.tsx");
  assert.match(step, /merge: "owner_only", sprint_plans: "owner_approves"/);
  assert.match(step, /WORDS\.merge\[m\]/);
  assert.match(step, /WORDS\.merge_high_risk/);
});

// ---- Add Project (onboarding-v2 task 5) ----------------------------------------

function loadTsx(file, imports = {}) {
  const source = read(file);
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}
const flowMod = loadTsx("components/onboard/OnboardFlow.tsx", { "@/lib/onboarding": onboarding });

test("adding a project walks storage, permissions, then About for that project", () => {
  const flow = flowMod.addProjectFlow("new app");
  assert.equal(flow.kind, "add_project");
  assert.equal(flow.steps.join(","), "storage,team,permissions,about");
  assert.equal(flow.href("storage"), "/hq/projects/add/setup?project=new%20app&step=storage");
  assert.equal(flow.after("storage"), "/hq/projects/add/setup?project=new%20app&step=team");
  assert.equal(flow.after("team"), "/hq/projects/add/setup?project=new%20app&step=permissions");
  assert.equal(flow.after("permissions"), "/hq/projects/add/setup?project=new%20app&step=about");
  assert.equal(flow.after("about"), "/hq/projects/new%20app?added=1");
});

test("onboarding's own flow is unchanged", () => {
  const flow = flowMod.onboardingFlow();
  assert.equal(flow.steps.join(","), onboarding.ENABLED_STEPS.join(","));
  assert.equal(flow.href("storage"), "/onboard?view=storage");
  assert.equal(flow.after("permissions"), "/onboard");
  assert.equal(flow.after("about"), "/hq?welcome=1");
});

test("the add-project flow uses the same routes and leaves onboarding's progress alone", () => {
  for (const step of ["StepStorage", "StepTeam", "StepPermissions", "StepAbout"]) {
    const src = read(`components/onboard/${step}.tsx`);
    assert.match(src, /flow: flow\.kind/, step);
    assert.match(src, /router\.push\(flow\.after\(/, step);
    assert.doesNotMatch(src, /router\.push\("\/onboard"\)/, step);
  }
  assert.match(read("app/api/onboard/storage/route.ts"), /if \(body\?\.flow !== "add_project"\)/);
  assert.match(read("app/api/onboard/team/route.ts"), /if \(body\?\.flow !== "add_project"\)/);
  assert.match(read("app/api/onboard/permissions/route.ts"), /if \(input\.flow !== "add_project"\)/);
  const complete = read("app/api/onboard/complete/route.ts");
  assert.match(complete, /if \(!adding\) await saveOnboardingStep/);
  assert.match(complete, /if \(adding && !asked\.has\(project\)\) continue;/);
  const setup = read("app/hq/projects/add/setup/page.tsx");
  assert.match(setup, /listProjects\(tenant\.tenant_id\)/);
  assert.match(setup, /AddProjectFlowProvider/);
  assert.match(read("components/projects/AddProjectForm.tsx"), /\/hq\/projects\/add\/setup\?project=/);
});

// team-presets task 6: the team step.
test("the team step saves each project's team, says hello, and advances", () => {
  const route = read("app/api/onboard/team/route.ts");
  assert.match(route, /TeamChange\.safeParse/);
  assert.match(route, /saveSettings\(/);
  assert.match(route, /postHellos\(db, tenant\.tenant_id, name, loaded\.settings\.team, next\.team\)/);
  assert.match(route, /saveProjectAnswers\(tenant\.tenant_id, p\.project, "team", team\)/);
  assert.match(route, /nextStep\("team"\)/);
  // Only the tenant's own projects.
  assert.match(route, /if \(!name \|\| !p\.change\.success\) continue/);
  const step = read("components/onboard/StepTeam.tsx");
  assert.match(step, /teamFromPreset\(DEFAULT_PRESET\)/);
  assert.match(step, /<TeamChooser/);
  assert.match(read("app/onboard/page.tsx"), /step === "team"/);
  assert.match(read("app/hq/projects/add/setup/page.tsx"), /step === "team"/);
});
