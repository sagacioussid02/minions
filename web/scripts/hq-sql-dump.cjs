/* eslint-disable @typescript-eslint/no-require-imports */
// Prints the SQL one lib/runs.ts reader sends, as {text, values} JSON with
// $1..$n placeholders, so a native Postgres test
// (tests/test_budget_holds_postgres.py) can run HQ's exact query next to the
// Python and SQL rule (#166). Not a test itself: the name doesn't match
// *-test.cjs.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const [fn, ...args] = process.argv.slice(2);
const source = fs.readFileSync(path.join(__dirname, "..", "lib/runs.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
let captured = null;
const query = async (strings, ...values) => {
  let text = strings[0];
  for (let i = 1; i < strings.length; i += 1) text += "$" + String(i) + strings[i];
  captured = { text, values };
  return [];
};
const mod = {};
vm.runInNewContext(compiled, {
  exports: mod,
  Number,
  Map,
  Set,
  require: (name) => (name === "./db" ? { sql: () => query } : require(name)),
});
mod[fn](...args).then(() => process.stdout.write(JSON.stringify(captured)));
