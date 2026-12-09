/* eslint-disable @typescript-eslint/no-require-imports */
// Shared by the script tests: lib/humanize.ts compiled once, for loaders whose
// module under test imports "./humanize" or "@/lib/humanize" (#244).
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

let cached = null;

function humanize() {
  if (cached) return cached;
  const source = fs.readFileSync(path.join(__dirname, "..", "lib/humanize.ts"), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod, JSON });
  cached = mod;
  return cached;
}

const NAMES = new Set(["./humanize", "@/lib/humanize"]);

/** Resolve the humanize module by import name, or fall back to `fallback`. */
function withHumanize(name, fallback) {
  return NAMES.has(name) ? humanize() : fallback(name);
}

module.exports = { humanize, withHumanize };
