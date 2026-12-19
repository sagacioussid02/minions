/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #166: the agent-chat surface (web/lib/agent-chat/cost.ts) and the
// Python crews (src/minions/cost.py) write to the same cost_log, and the
// TS file claims to mirror the Python pricing table. It didn't: opus-4.7
// was priced $15/$75 per 1M here vs $5/$25 in Python, and the tier-only
// lookup never reached the versioned row at all — so the same Opus 4.7
// call billed 3x differently depending on which runtime recorded it.
// This test parses the Python PRICING table and probes the TS estimator
// with the same model ids, so the two tables can't drift apart again.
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
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    console,
    require: () => stub,
  });
  return mod;
}

function pythonPricing() {
  const source = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "minions", "cost.py"),
    "utf8",
  );
  const block = source.match(/PRICING: dict\[str, dict\[str, float\]\] = \{([\s\S]*?)\n\}/);
  assert.ok(block, "could not find the PRICING table in src/minions/cost.py");
  const table = {};
  const row = /"([^"]+)":\s*\{\s*"input":\s*([\d.]+),\s*"output":\s*([\d.]+)\s*\}/g;
  for (const m of block[1].matchAll(row)) {
    table[m[1]] = { input: Number(m[2]), output: Number(m[3]) };
  }
  assert.ok(Object.keys(table).length >= 6, "Python PRICING table looks incomplete");
  return table;
}

const { estimateCostUsd } = load("lib/agent-chat/cost.ts");
const py = pythonPricing();
const M = 1_000_000;

// Model ids as each runtime sees them; the expected price is the Python
// table's row for that id (versioned row when the id names one, else the
// tier row — the same selection cost.py's estimate_cost_usd makes).
const probes = [
  ["claude-opus-4-7", "opus-4.7"],
  ["opus-4.7", "opus-4.7"],
  ["claude-opus-4-1", "opus"],
  ["opus", "opus"],
  ["claude-sonnet-4-6", "sonnet-4.6"],
  ["sonnet", "sonnet"],
  ["claude-haiku-4-5", "haiku-4.5"],
  ["haiku", "haiku"],
];

test("agent-chat prices every model id at the Python table's rate", () => {
  for (const [model, key] of probes) {
    const expected = py[key].input + py[key].output; // 1M in + 1M out
    assert.equal(
      estimateCostUsd(model, M, M),
      expected,
      `${model} should bill like Python's "${key}" row ($${expected} per 1M+1M)`,
    );
  }
});

test("unknown models still cost 0 rather than a guessed price", () => {
  assert.equal(estimateCostUsd("gpt-5", M, M), 0);
  assert.equal(estimateCostUsd("gemini-3.5-flash-lite", M, M), 0);
});
