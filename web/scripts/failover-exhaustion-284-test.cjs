/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #284: when the LLM failover cascade is exhausted, HQ names every
// step and why it didn't serve, instead of only the primary's error; and a
// cascade with no cross-account fallback shows a config warning.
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
    Date,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": load("lib/roles.ts"), "./error-presentation": ep });
const vocab = load("lib/vocabulary.ts");

const CREDIT = "BadRequestError: Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing";

// The string LLMProvidersExhaustedError produces (src/minions/llm_failover.py).
function exhausted(reasons) {
  return `all LLM providers exhausted: ${reasons.join("; ")}`;
}

test("a credit outage with no fallback keys names every step, not just the primary", () => {
  const raw = exhausted([
    `anthropic: ${CREDIT}`,
    "openrouter: skipped, no key configured",
    `anthropic-haiku: ${CREDIT}`,
    "gemini-free: skipped, no key configured",
  ]);
  const p = ep.presentError(raw);
  assert.equal(
    p.headline,
    "No AI provider could serve this run — anthropic: out of credits · openrouter: no key configured · anthropic-haiku: out of credits · gemini-free: no key configured.",
  );
  assert.equal(p.detail, raw);
  assert.equal(p.rewritten, true);
  assert.doesNotMatch(p.headline, /^The AI provider account is out of credits/);
});

test("no configured fallback at all says so in the lead", () => {
  const p = ep.presentError(
    exhausted([
      `anthropic: ${CREDIT}`,
      "openrouter: skipped, no key configured",
      "gemini-free: skipped, no key configured",
    ]),
  );
  assert.match(p.headline, /^No AI provider could serve this run, and no fallback provider is configured — /);
});

test("a configured fallback that also broke reads differently from an unconfigured one", () => {
  const p = ep.presentError(
    exhausted([
      "anthropic: AuthenticationError: invalid x-api-key",
      "openrouter: APIStatusError: 402 Payment Required",
      "anthropic-haiku: AuthenticationError: invalid x-api-key",
      "gemini-free: worst-case $0.91 exceeds the $0.75 per-call cap",
    ]),
  );
  assert.equal(
    p.headline,
    "No AI provider could serve this run — anthropic: key rejected · openrouter: out of credits · anthropic-haiku: key rejected · gemini-free: over the per-call price cap.",
  );
});

test("a reason containing '; ' does not split into a fake step", () => {
  const p = ep.presentError(
    exhausted(["anthropic: Overloaded; retry later", "openrouter: skipped, no key configured"]),
  );
  assert.equal(p.headline, "No AI provider could serve this run, and no fallback provider is configured — anthropic: rate-limited or overloaded · openrouter: no key configured.");
});

test("an exhausted error wrapped by a crew error is still recognised", () => {
  const p = ep.presentError(`Crew failed: ${exhausted([`anthropic: ${CREDIT}`, "openrouter: skipped, no key configured"])}`);
  assert.match(p.headline, /^No AI provider could serve this run/);
});

test("a plain single-provider credit error keeps its existing headline", () => {
  assert.equal(
    ep.presentError(CREDIT).headline,
    "The AI provider account is out of credits — the run could not call the model.",
  );
});

test("the job-failure feed row carries the per-step headline", () => {
  const raw = exhausted([`anthropic: ${CREDIT}`, "openrouter: skipped, no key configured"]);
  const line = renderer.describe({
    ts: "2026-12-10T12:00:00Z", event: "job_dead", project: "demo-site", role: null,
    error: raw, payload: { kind: "weekly_planning", attempt: 3, max_attempts: 3 },
  });
  assert.match(line, /anthropic: out of credits · openrouter: no key configured/);
});

test("the unconfigured-fallback warning renders as a plain-language feed row", () => {
  const line = renderer.describe({
    ts: "2026-12-10T12:00:00Z", event: "llm_fallback_unconfigured", project: "demo-site", role: "planning",
    error: "no fallback provider configured (openrouter, gemini-free skipped: no key)",
    payload: { steps: ["openrouter", "gemini-free"] },
  });
  assert.equal(
    line,
    "No fallback AI provider is configured (openrouter, gemini-free have no key): an Anthropic outage will stop this workspace's crews",
  );
  assert.equal(vocab.eventPhrase("llm_fallback_unconfigured"), "has no fallback AI provider");
});

test("the feed highlights the warning like the other LLM incidents", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "components/river/River.tsx"), "utf8");
  assert.match(src, /event\.event === "llm_fallback_unconfigured"/);
});
