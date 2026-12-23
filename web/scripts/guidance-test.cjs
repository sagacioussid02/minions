const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function setup() {
  const rows = [
    { tenant: "a", project: "demo", name: "Demo", guidance: "" },
    { tenant: "b", project: "demo", name: "Demo", guidance: "other tenant" },
  ];
  let tenant = "a";
  const db = async (strings, ...values) => {
    const query = strings.join("?");
    if (query.includes("SELECT")) {
      assert.match(query, /WHERE tenant_id = \?/);
      return rows.filter((row) => row.tenant === values[0]);
    }
    assert.match(query, /WHERE tenant_id = \? AND project = \?/);
    const row = rows.find((item) => item.tenant === values[1] && item.project === values[2]);
    if (!row) return [];
    row.guidance = values[0];
    return [{ project: row.project }];
  };
  const source = fs.readFileSync(path.join(__dirname, "../app/api/guidance/route.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  const requireMock = (name) => {
    if (name === "next/server") return { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } };
    if (name === "@/lib/db") return { sql: () => db };
    if (name === "@/lib/tenant") return { getTenantId: async () => tenant };
    throw new Error(`unexpected import: ${name}`);
  };
  vm.runInNewContext(compiled, { exports, require: requireMock });
  return { api: exports, rows, setTenant: (value) => { tenant = value; } };
}

test("guidance is saved, cleared and read only within the signed-in tenant", async () => {
  const { api, rows, setTenant } = setup();
  const request = (guidance) => ({ json: async () => ({ project: "demo", guidance }) });
  assert.equal((await api.PUT(request("  Focus on docs  "))).status, 200);
  assert.equal(rows[0].guidance, "Focus on docs");
  assert.equal(rows[1].guidance, "other tenant");
  setTenant("b");
  const listed = await api.GET();
  assert.equal(listed.body.projects.length, 1);
  assert.equal(listed.body.projects[0].guidance, "other tenant");
  assert.equal((await api.PUT(request(""))).status, 200);
  assert.equal(rows[1].guidance, "");
  setTenant("c");
  assert.equal((await api.PUT(request("not mine"))).status, 404);
});

test("invalid guidance is rejected without updating a project", async () => {
  const { api, rows } = setup();
  for (const body of [null, { project: "demo", guidance: 7 }, { project: "demo", guidance: "x".repeat(4001) }]) {
    const result = await api.PUT({ json: async () => body });
    assert.equal(result.status, 400);
  }
  assert.equal(rows[0].guidance, "");
});

test("one-off requests fail explicitly while the worker is unavailable", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../app/api/requests/route.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  const imports = {
    "next/server": { NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) } },
    "@/lib/tenant": { getCurrentTenant: async () => ({ tenant_id: "a" }) },
    "@/lib/db": { sql: () => { throw new Error("request must not be queued"); } },
  };
  vm.runInNewContext(compiled, { exports, require: (name) => {
    if (!(name in imports)) throw new Error(`unexpected import: ${name}`);
    return imports[name];
  } });
  const result = await exports.POST();
  assert.equal(result.status, 503);
  assert.match(result.body.error, /unavailable/);
});

function loadPanelHelpers() {
  const source = fs.readFileSync(path.join(__dirname, "../components/crew/GuidancePanel.tsx"), "utf8");
  const slice = source.slice(
    source.indexOf("export function pickProject"),
    source.indexOf("export function guidanceRows"),
  );
  const compiled = ts.transpileModule(slice, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod });
  return { source, pickProject: mod.pickProject };
}

test("the instructions card picks the selected project, else the first registered one", () => {
  const { pickProject } = loadPanelHelpers();
  const projects = [
    { project: "alpha", name: "Alpha", guidance: "" },
    { project: "beta", name: "Beta", guidance: "focus" },
  ];
  assert.equal(pickProject([], null), null);
  assert.equal(pickProject(projects, null).project, "alpha");
  assert.equal(pickProject(projects, "beta").project, "beta");
  assert.equal(pickProject(projects, "beta").guidance, "focus");
  // A pick whose project was since removed falls back to the first project.
  assert.equal(pickProject(projects, "gone").project, "alpha");
});

test("the instructions card is a project selector with one editor, not stacked editors", () => {
  const { source } = loadPanelHelpers();
  assert.match(source, /<select/);
  assert.match(source, /pickProject\(query\.data\.projects, selected\)/);
  assert.match(source, /<GuidanceEditor key=\{project\.project\} project=\{project\} \/>/);
  assert.doesNotMatch(source, /projects\.map\(\(project\) => <GuidanceEditor/);
});
