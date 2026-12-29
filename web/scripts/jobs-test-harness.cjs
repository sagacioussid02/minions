/* eslint-disable @typescript-eslint/no-require-imports */
// Shared harness for the job-enqueue route tests (epic #212, WS4): compiles
// the real TypeScript modules into a VM with a fake database and a recording
// Actions dispatcher.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

function compile(file, imports, extraGlobals = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    console: { error: () => {}, log: () => {}, warn: () => {} },
    require: (name) => {
      if (!(name in imports)) throw new Error(`unexpected import: ${name}`);
      return imports[name];
    },
    ...extraGlobals,
  });
  return mod;
}

/** A tagged-template stand-in for the Neon client that models the jobs table's dedupe index. */
function fakeDb({ failInserts = false } = {}) {
  const jobs = [];
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    if (/INSERT INTO jobs/.test(text)) {
      if (failInserts) throw new Error("connection refused");
      const [tenantId, project, kind, dedupeKey, payload] = values;
      if (jobs.some((j) => j.dedupeKey === dedupeKey && j.status === "pending")) return [];
      const job = { id: `job-${jobs.length + 1}`, tenantId, project, kind, dedupeKey, payload: JSON.parse(payload), status: "pending" };
      jobs.push(job);
      return [{ id: job.id }];
    }
    if (/SELECT id::text FROM jobs/.test(text)) {
      const [, dedupeKey] = values;
      return jobs.filter((j) => j.dedupeKey === dedupeKey && j.status === "pending").map((j) => ({ id: j.id }));
    }
    return [];
  };
  db.jobs = jobs;
  return db;
}

function loadJobs({ dispatched = true, env = {} } = {}) {
  const dispatches = [];
  const jobs = compile(
    "lib/jobs.ts",
    {
      "./actions-dispatch": {
        dispatchTenantWorkflow: async (workflow, inputs) => {
          dispatches.push([workflow, inputs]);
          return dispatched;
        },
      },
      "./writer-stamp": {
        writerStamp: () => ({
          writer_fleet: "web",
          writer_commit: "test-commit",
          writer_db: "test-endpoint/test-db",
        }),
      },
    },
    { process: { env } },
  );
  return { jobs, dispatches };
}

module.exports = { compile, fakeDb, loadJobs };
