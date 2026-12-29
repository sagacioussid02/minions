/* eslint-disable @typescript-eslint/no-require-imports */
// crew-context task 3: the console shows the lines the agents read. The
// sample in crew-context.json was rendered by the Python line functions;
// the TypeScript port must give the same lines from the same inputs.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, JSON, Math, Object, Map, Set, Date, Number, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const presets = { default: require("../lib/generated/team-presets.json") };
const DATA = require("../lib/generated/crew-context.json");
const team = load("lib/team.ts", { "./generated/team-presets.json": presets });
const settings = load("lib/settings.ts");
const cc = load("lib/crew-context.ts", {
  "./generated/crew-context.json": { default: DATA },
  "./generated/team-presets.json": presets,
  "./settings": settings,
  "./team": team,
});
const { inputs, lines } = DATA.sample;
const same = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b));

test("each section's lines match the Python rendering of the sample", () => {
  same(cc.dossierLines(inputs.dossier.published, cc.summaryLines(inputs.dossier.markdown)), lines.dossier);
  same(cc.permissionsLines(inputs.permissions, inputs.consent), lines.permissions);
  same(cc.goalLines(inputs.goal), lines.goal);
  same(cc.planLines(inputs.plan), lines.plan);
  same(cc.teamLines(inputs.team, inputs.project, inputs.names), lines.crew);
  same(cc.knowledgeLines(inputs.learning), lines.knowledge);
});

test("the sections come in the agents' order", () => {
  same(cc.SECTION_ORDER, ["dossier", "permissions", "risk", "goal", "plan", "crew", "knowledge", "escalation"]);
});

function fakeDb(answers) {
  return async (strings) => {
    const q = strings.join("?");
    for (const [needle, value] of answers) {
      if (q.includes(needle)) {
        if (value instanceof Error) throw value;
        return value;
      }
    }
    return [];
  };
}

const LOADED = {
  settings: { permissions: inputs.permissions, team: inputs.team },
  version: 4,
  source: "saved",
};

test("built from the records, with each one's source", async () => {
  const db = fakeDb([
    ["FROM decisions", [{ id: "abcdef1234", status: "approved", sprint_number: 5, plan: { goal: "Ship it", goal_source: "owner" } }]],
    ["FROM project_directions", [{ version: 2, status: "approved", body: inputs.plan }]],
    ["FROM agent_learning", []],
  ]);
  const out = await cc.loadCrewContext(db, "t", {
    project: "demo",
    settings: LOADED,
    dossier: { markdown: inputs.dossier.markdown, published: true, commit_sha: "1234567890" },
    names: inputs.names,
  });
  same(out.map((s) => s.key), cc.SECTION_ORDER);
  const by = Object.fromEntries(out.map((s) => [s.key, s]));
  assert.equal(by.permissions.source, "project settings v4");
  assert.equal(by.goal.lines[0], "Sprint 5: Ship it");
  assert.equal(by.goal.source, "sprint plan abcdef12 (approved)");
  assert.equal(by.plan.source, "direction v2, approved");
  assert.equal(by.dossier.source, "dossier 1234567");
  same(by.escalation.lines, DATA.escalation);
});

test("a record that cannot be read is marked, not guessed", async () => {
  const db = fakeDb([["FROM decisions", new Error("db down")]]);
  const out = await cc.loadCrewContext(db, "t", { project: "demo", settings: null, dossier: undefined, names: {} });
  const by = Object.fromEntries(out.map((s) => [s.key, s]));
  for (const k of ["dossier", "permissions", "goal", "crew"]) {
    assert.match(by[k].missing, /could not be read/, k);
    assert.equal(by[k].lines.length, 0, k);
  }
  assert.equal(by.plan.lines[0], "No ten-sprint plan yet.");
});
