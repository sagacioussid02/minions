/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #244: no raw error, payload or enum as primary UI text.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { humanize } = require("./humanize-module.cjs");

const h = humanize();

test("known failures become one short sentence plus the error class", () => {
  const cases = [
    ["1 validation error for QuestionRecord\nstatus\n  Field required [type=missing, input_value={'role': 'assistant', 'content': 'Great'}]",
      "A stored QuestionRecord record didn't match the expected format (status).", "ValidationError"],
    ["InsufficientPrivilege: new row violates row-level security policy (USING expression) for table \"engineer_runs\"",
      "The database refused a write for this workspace (access rule).", "InsufficientPrivilege"],
    ["Connection unexpectedly closed", "Lost the connection to the database; it will be retried.", null],
    ["LLMProvidersExhaustedError: all LLM providers exhausted: anthropic: 401", "No AI provider was available for this run.", "LLMProvidersExhaustedError"],
    ["400 Your credit balance is too low to access the Anthropic API", "The AI provider account is out of credit.", null],
    ["AuthenticationError: Error code: 401 - invalid x-api-key", "The AI provider rejected the API key.", "AuthenticationError"],
    ["project 'hello-minions' not found in tenant manifests", "The settings for project hello-minions couldn't be loaded.", null],
  ];
  for (const [raw, headline, kind] of cases) {
    const out = h.humanizeError(raw);
    assert.equal(out.headline, headline, raw);
    assert.equal(out.kind, kind, raw);
    assert.equal(out.raw, raw.trim());
  }
});

test("an unknown error keeps its first sentence, without class prefix or dumped payload", () => {
  const out = h.humanizeError("RuntimeError: engine stalled {'detail': 'x', 'trace': [1, 2]}\nTraceback ...");
  assert.equal(out.headline, "engine stalled");
  assert.equal(out.kind, "RuntimeError");
  assert.equal(h.humanizeError(""), null);
});

test("text is cut at word boundaries", () => {
  assert.equal(
    h.clip("1 validation error for QuestionRecord status Input should be", 40),
    "1 validation error for QuestionRecord…",
  );
  assert.equal(h.clip("short", 40), "short");
});

test("a serialized chat message shows only what was said", () => {
  assert.equal(h.unwrapMessage('{"role": "assistant", "content": "Great — first things first"}'), "Great — first things first");
  assert.equal(h.unwrapMessage('{"role": "assistant", "content": [{"type": "text", "text": "Hi"}]}'), "Hi");
  assert.equal(h.unwrapMessage("plain words"), "plain words");
  assert.equal(h.unwrapMessage("{not json"), "{not json");
});

test("one job-status vocabulary", () => {
  assert.equal(h.jobStatusLabel("dead"), "failed");
  assert.equal(h.jobStatusLabel("pending", "boom"), "retrying");
  assert.equal(h.jobStatusLabel("pending", null), "queued");
  assert.equal(h.jobStatusLabel("succeeded"), "done");
});

test("meeting turns are unwrapped on both the summary and the live paths", () => {
  const queries = fs.readFileSync(path.join(__dirname, "../lib/queries.ts"), "utf8");
  assert.match(queries, /const full = unwrapMessage\(String\(payload\.content/);
  const stream = fs.readFileSync(path.join(__dirname, "../app/api/meetings/[run_id]/stream/route.ts"), "utf8");
  assert.match(stream, /const full = unwrapMessage\(String\(payload\.content/);
  assert.match(stream, /content_preview: clip\(full, 280\)/);
});

test("activity rows keep the raw error one click away", () => {
  const river = fs.readFileSync(path.join(__dirname, "../components/river/River.tsx"), "utf8");
  assert.match(river, /<details[\s\S]*?\{event\.error\}<\/pre>/);
});
