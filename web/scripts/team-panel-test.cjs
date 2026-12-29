/* eslint-disable @typescript-eslint/no-require-imports */
// team-presets task 4: the Team panel lists the team's seats with names,
// marks shared seats, and keeps members who left as former crew.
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
    exports: mod, JSON, Math, Object, Map, Set,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const team = load("lib/team.ts", {
  "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") },
});
const words = { default: require("../lib/generated/project-settings-wording.json") };
const panel = load("lib/team-panel.ts", {
  "./generated/project-settings-wording.json": words,
  "./roles": load("lib/roles.ts"),
  "./team": team,
});
const LEAN = team.teamFromPreset("lean");
const profiles = [
  { agent_id: "engineer@app", role: "engineer", display_name: "Ana" },
  { agent_id: "engineer@app#1", role: "engineer", display_name: "Ben" },
  { agent_id: "engineer@app#2", role: "engineer", display_name: "Cy" },
  { agent_id: "manager@app", role: "manager", display_name: "Mo" },
  { agent_id: "qa_engineer@shared", role: "qa_engineer", display_name: "Quin" },
  { agent_id: "engineer@other", role: "engineer", display_name: "Elsewhere" },
];

test("no team: the panel asks the owner to choose and lists nobody as former", () => {
  const data = panel.teamPanel("app", null, profiles);
  assert.equal(data.chosen, false);
  assert.match(data.notice, /Choose a team/);
});

test("Lean: seats in order with names, shared seats marked", () => {
  const data = panel.teamPanel("app", LEAN, profiles);
  assert.equal(data.label, "Lean");
  assert.equal(
    data.members.map((m) => `${m.title}|${m.name ?? ""}|${m.shared}`).join(","),
    "Product Owner||false,Principal Engineer||false,Engineer 1|Ana|false,Engineer 2|Ben|false," +
      "QA Engineer|Quin|true,Auditor||true,Security||true",
  );
});

test("members who left are former crew; other projects' members are not", () => {
  const data = panel.teamPanel("app", LEAN, profiles);
  assert.equal(data.former.map((m) => `${m.id}|${m.name}`).join(","), "engineer@app#2|Cy,manager@app|Mo");
});

test("an adjusted team says so", () => {
  assert.equal(panel.teamLabel({ ...LEAN, engineers: 3 }), "Lean, adjusted");
  assert.equal(panel.teamLabel(team.teamFromPreset("full")), "Full");
});
