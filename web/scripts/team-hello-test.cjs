/* eslint-disable @typescript-eslint/no-require-imports */
// team-presets task 5: members who join say hello once; shared seats once per
// workspace; Meet your crew reopens only for newcomers.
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
    exports: mod, JSON, Math, Object, Map, Set, Date, Number,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const team = load("lib/team.ts", {
  "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") },
});
const hello = load("lib/team-hello.ts", { "./team": team });
const LEAN = team.teamFromPreset("lean");
const FULL = team.teamFromPreset("full");
const keys = (hs) => hs.map((h) => h.roster_key).join(",");

test("a first team: the whole crew says hello", () => {
  const hs = hello.hellosFor("app", null, LEAN, {}, new Map());
  assert.equal(
    keys(hs),
    "product_owner@app,principal_engineer@app,engineer@app,engineer@app,qa_engineer@shared,chief_auditor@shared,security_champion@shared",
  );
  assert.equal(hs.length, 7);
});

test("turning on the Manager: only the Manager says hello", () => {
  const hs = hello.hellosFor("app", LEAN, { ...LEAN, manager: true }, { app: LEAN }, new Map([["manager@app", "Mo"]]));
  assert.equal(hs.length, 1);
  assert.equal(hs[0].intro, "Hi, I'm Mo, an Engineering Manager on app. I run the sprint: who does what, and that it lands.");
});

test("a shared seat says hello once per workspace", () => {
  const hs = hello.hellosFor("b", null, LEAN, { a: LEAN }, new Map());
  assert.equal(keys(hs), "product_owner@b,principal_engineer@b,engineer@b,engineer@b");
  const full = hello.hellosFor("b", null, FULL, { a: LEAN }, new Map([["ui_healthchecker@shared", "Uma"]]));
  assert.ok(keys(full).includes("ui_healthchecker@shared"));
  const ui = full.find((h) => h.role === "ui_healthchecker");
  assert.match(ui.intro, /^Hi, I'm Uma, a UI Healthchecker across your projects\./);
});

test("an unnamed member introduces the seat", () => {
  const [po] = hello.hellosFor("app", null, LEAN, {}, new Map());
  assert.match(po.intro, /^Hi, I'm the new Product Owner on app\. I turn your goals into sprint plans/);
});

test("fewer engineers: nobody says hello", () => {
  assert.equal(hello.hellosFor("app", FULL, { ...FULL, engineers: 2 }, { app: FULL }, new Map()).length, 0);
});

test("Meet your crew: never seen shows everyone; after that only newer hellos", () => {
  const members = [{ agentId: "manager@app" }, { agentId: "engineer@app" }];
  const hellos = [
    { roster_key: "manager@app", at: "2026-12-18T10:00:00Z" },
    { roster_key: "engineer@app", at: "2026-12-17T10:00:00Z" },
  ];
  assert.equal(hello.crewToShow(members, hellos, null).length, 2);
  assert.equal(hello.crewToShow(members, hellos, "2026-12-18T09:00:00Z").map((m) => m.agentId).join(","), "manager@app");
  assert.equal(hello.crewToShow(members, hellos, "2026-12-18T11:00:00Z").length, 0);
});
