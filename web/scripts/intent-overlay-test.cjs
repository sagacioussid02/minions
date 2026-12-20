/* eslint-disable @typescript-eslint/no-require-imports */
// ten-sprint-plan task 2: the goals overlay and onboarding's goal fields.
// The form maps to the next 4 sprint numbers, blanks are dropped, dates are
// refused in the owner's words, and onboarding checks every project's goals
// before it saves anything.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    console,
    JSON,
    Date,
    Object,
    String,
    Number,
    Array,
    Set,
    RegExp,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const settings = load("lib/settings.ts");
const input = load("lib/settings-input.ts", { "./settings": settings });
const intent = load("lib/intent.ts", { "./settings": settings, "./settings-input": input });

test("the form maps goals to the window and drops blanks", () => {
  const change = intent.changeFromForm(
    { vision: "  A calm inbox ", targets: "Ten teams\n\n Fewer tickets \n", goals: ["", "Billing", "", "Search"] },
    [5, 6, 7, 8],
  );
  assert.equal(change.kind, "intent");
  assert.equal(change.vision, "A calm inbox");
  assert.equal(change.targets.join("|"), "Ten teams|Fewer tickets");
  assert.equal(change.sprint_goals.map((g) => `${g.sprint}:${g.text}`).join(","), "6:Billing,8:Search");
  assert.equal(intent.intentProblem(change), null);
});

test("a stored intent fills the form by sprint number", () => {
  const form = intent.formFromIntent(
    { vision: "v", targets: ["a", "b"], sprint_goals: [{ sprint: 7, text: "x" }] },
    [5, 6, 7, 8],
  );
  assert.equal(form.targets, "a\nb");
  assert.equal(form.goals.join("|"), "||x|");
});

test("problems in the owner's words", () => {
  const w = [1, 2, 3, 4];
  const problem = (form) => intent.intentProblem(intent.changeFromForm(form, w));
  assert.equal(problem({ vision: "Live by March", targets: "", goals: [] }), "Name sprints, not dates.");
  assert.equal(problem({ vision: "", targets: "", goals: ["Ship 2027-01-05"] }), "Name sprints, not dates.");
  assert.equal(problem({ vision: "x".repeat(601), targets: "", goals: [] }), "The vision is at most 600 characters.");
  assert.equal(problem({ vision: "", targets: "a\nb\nc\nd\ne\nf", goals: [] }), "Up to 5 targets, each at most 200 characters.");
  assert.equal(problem({ vision: "", targets: "", goals: ["y".repeat(201)] }), "Each sprint goal is at most 200 characters.");
  assert.ok(intent.formIsEmpty({ vision: " ", targets: "", goals: ["", " "] }));
  assert.equal(intent.formIsEmpty({ vision: "", targets: "", goals: ["", "g"] }), false);
});

test("the overlay route is the owner's, tenant-scoped, compare-and-set", () => {
  const route = read("app/api/settings/intent/route.ts");
  assert.match(route, /resolveProject\(tenant\.tenant_id/);
  assert.match(route, /expectedVersion: body\.version/);
  const lib = read("lib/intent.ts");
  assert.match(lib, /goalsOutsideWindow/);
  assert.match(lib, /loaded\.version !== opts\.expectedVersion/);
});

test("the overlay opens from HQ and the project page", () => {
  assert.match(read("app/hq/page.tsx"), /<IntentOverlay project=\{p\.slug\}/);
  assert.match(read("app/hq/projects/[slug]/page.tsx"), /<IntentPanel/);
  assert.match(read("components/project/IntentPanel.tsx"), /WORDS\.goal_source\.owner/);
});

test("onboarding shows the same fields and checks every project before saving", () => {
  const step = read("components/onboard/StepAbout.tsx");
  for (const k of ["WORDS.intent.vision", "WORDS.intent.targets", "WORDS.intent.sprint_goals"]) {
    assert.ok(step.includes(k), k);
  }
  const route = read("app/api/onboard/complete/route.ts");
  const check = route.indexOf("intentProblem(changeFromForm");
  const firstWrite = route.indexOf("saveProjectAnswers(tenant.tenant_id");
  assert.ok(check > 0 && check < firstWrite, "goals are checked before any write");
  assert.match(route, /saveIntent\(db, tenant\.tenant_id, name, form/);
  assert.match(route, /goals_not_saved/);
});
