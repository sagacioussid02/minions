/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #244: HQ never renders a raw backend error, JSON blob, or enum
// name as primary UI text. One presentation layer rewrites known error
// families into human headlines and keeps the raw text as detail.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const ep = load("lib/error-presentation.ts");

const PYDANTIC =
  "1 validation error for QuestionRecord status Field required [type=missing, input_value={'role': 'assistant', 'content': 'Great — first things first, a…', 'is_valid': True}, input_type=dict]";

test("a Pydantic validation dump becomes a human headline, raw kept as detail", () => {
  const p = ep.presentError(PYDANTIC);
  assert.match(p.headline, /QuestionRecord/);
  assert.match(p.headline, /'status' field was missing/);
  assert.ok(!p.headline.includes("input_value"), "headline must not contain the raw dump");
  assert.equal(p.detail, PYDANTIC);
  assert.equal(p.rewritten, true);
});

test("an unexpected enum value is described, not dumped", () => {
  const raw =
    "1 validation error for Decision\ntype\n  Input should be 'feature', 'bug' or 'other' [type=enum, input_value='charter', input_type=str]";
  const p = ep.presentError(raw);
  assert.match(p.headline, /Decision/);
  assert.match(p.headline, /unexpected value/);
  assert.ok(!p.headline.includes("input_value"));
});

test("provider auth, credit and rate-limit failures get specific headlines", () => {
  assert.match(ep.presentError('API Error: 401 {"error":{"code":"invalid_api_key"}}').headline, /rejected the API key/);
  assert.match(ep.presentError("400 Your credit balance is too low to access the Anthropic API").headline, /out of credits/);
  assert.match(ep.presentError("529 overloaded_error").headline, /rate-limited|overloaded/);
});

test("a database permission failure is named plainly", () => {
  const p = ep.presentError("InsufficientPrivilege: permission denied for table engineer_runs (row-level security)");
  assert.match(p.headline, /permission check blocked/);
});

test("short plain errors pass through unchanged; long ones truncate at a word boundary", () => {
  assert.equal(ep.presentError("Connection unexpectedly closed").headline, "Connection unexpectedly closed");
  assert.equal(ep.presentError("Connection unexpectedly closed").rewritten, false);
  const long = "word ".repeat(100).trim();
  const p = ep.presentError(long);
  assert.ok(p.headline.length <= 161);
  assert.ok(p.headline.endsWith("…"));
  assert.ok(!p.headline.slice(0, -1).endsWith("wor"), "no mid-word cuts");
  assert.equal(p.detail, long);
});

test("empty input presents as empty", () => {
  for (const input of [null, ""]) {
    const p = ep.presentError(input);
    assert.equal(p.headline, "");
    assert.equal(p.detail, "");
    assert.equal(p.rewritten, false);
  }
});

test("one status vocabulary: a dead job is 'Failed'", () => {
  assert.equal(ep.JOB_STATUS_LABEL.dead, "Failed");
  assert.equal(ep.JOB_STATUS_LABEL.pending, "Pending");
  assert.equal(ep.JOB_STATUS_LABEL.running, "Running");
  assert.equal(ep.JOB_STATUS_LABEL.succeeded, "Succeeded");
});

test("enum names humanize to prose", () => {
  assert.equal(ep.humanizeEventName("crew_finished"), "Crew finished");
  assert.equal(ep.humanizeEventName("pr_sync"), "Pr sync");
});
