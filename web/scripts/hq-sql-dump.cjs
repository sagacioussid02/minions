/* eslint-disable @typescript-eslint/no-require-imports */
// Prints the SQL one HQ reader sends, as {text, values} JSON with $1..$n
// placeholders, so a native Postgres test can run HQ's exact query next to
// the Python rule (#166, tests/test_budget_holds_postgres.py; #789,
// tests/test_hq_questions_waiting_postgres.py). Not a test itself: the name
// doesn't match *-test.cjs.
//
//   node scripts/hq-sql-dump.cjs [lib/file.ts] fn [--db] args...
//
// The file defaults to lib/runs.ts, whose readers call sql() from ./db.
// With --db the reader takes the query function as its first argument
// (lib/questions-waiting.ts, lib/queries.ts openQuestionsQuery). An argument
// that starts with { or is null is parsed as JSON. Other relative imports
// get inert stubs: the reader must build its SQL from its arguments alone.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const argv = process.argv.slice(2);
const file = argv[0] && argv[0].endsWith(".ts") ? argv.shift() : "lib/runs.ts";
const fn = argv.shift();
const dbArg = argv[0] === "--db";
if (dbArg) argv.shift();
const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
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
  Date,
  require: (name) =>
    name === "./db"
      ? { sql: () => query }
      : name.startsWith("./")
        ? new Proxy({}, { get: () => () => undefined })
        : require(name),
});
const args = argv.map((a) => (a === "null" || a.startsWith("{") ? JSON.parse(a) : a));
const call = dbArg ? mod[fn](query, ...args) : mod[fn](...args);
Promise.resolve(call).then(() => process.stdout.write(JSON.stringify(captured)));
