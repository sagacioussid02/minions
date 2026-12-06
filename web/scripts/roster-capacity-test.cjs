/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const root = path.join(__dirname, "..");
const modulesDir = process.env.MINIONS_WEB_NODE_MODULES ?? path.join(root, "node_modules");
const ts = require(path.join(modulesDir, "typescript"));

function load(file) {
  const source = fs.readFileSync(path.join(root, file), "utf8");
  const compiled = ts.transpileModule(source, {
    fileName: "test.ts",
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports });
  return exports;
}

test("roster and team capacity summaries count seats consistently", () => {
  const rosterCapacity = load("lib/roster-capacity.ts");
  const pools = load("lib/pools.ts");
  const agents = [
    { role: "manager", seats: 1, project: "hello-minions", in_flight: false, status: "available" },
    { role: "engineer", seats: 2, project: null, in_flight: false, status: "available" },
    { role: "intern", seats: 1, project: null, in_flight: true, status: "running" },
    { role: "qa_engineer", seats: 1, project: null, in_flight: false, status: "blocked" },
  ];

  const capacity = rosterCapacity.buildRosterCapacity(agents);
  const totalSeats = capacity.reduce((total, bucket) => total + bucket.total, 0);
  assert.equal(totalSeats, rosterCapacity.countSeats(agents));
  assert.equal(capacity.find((bucket) => bucket.bucket === "delivery").total, 4);
  assert.equal(capacity.find((bucket) => bucket.bucket === "delivery").assigned, 2);

  const poolCapacity = pools.computePoolCapacity(agents);
  const engineering = poolCapacity.find((pool) => pool.pool === "engineering");
  const qa = poolCapacity.find((pool) => pool.pool === "qa");
  assert.deepEqual(
    [engineering.available, engineering.running, engineering.assigned],
    [2, 1, 0],
  );
  assert.equal(qa.blocked, 1);
});
