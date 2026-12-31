/* eslint-disable @typescript-eslint/no-require-imports */
// #225 on the web side: a roster chat turn survives Anthropic running out of
// credit by moving to Gemini's free tier, and only where the free tier is allowed.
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
    exports: mod, JSON, String, Number, Array, Error, Promise, process: { env: {} },
    console: { warn() {}, log() {}, error() {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const chat = load("lib/agent-chat/chat.ts", {
  "@anthropic-ai/sdk": function Anthropic() {},
  "./context": { teamMemberLine: () => "", operatorQuestionsSection: () => null, workStateSection: () => null },
});

const CONTEXT = {
  persona: "You are the PO.", role: "product_owner", displayName: "Pat",
  teammates: [], learning: [], transcriptSnippets: [], dossierExcerpt: null, coldStart: false,
};

function apiError(status, message) {
  const e = new Error(message);
  e.status = status;
  return e;
}

function anthropicThat(fails) {
  return {
    messages: {
      create: async () => {
        if (fails) throw fails;
        return { content: [{ type: "text", text: "from claude" }], usage: { input_tokens: 3, output_tokens: 4 } };
      },
    },
  };
}

function gemini(calls, { ok = true, text = "from gemini" } = {}) {
  return async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body), auth: init.headers.Authorization });
    return {
      ok,
      status: ok ? 200 : 429,
      text: async () => "quota",
      json: async () => ({
        choices: [{ message: { content: text } }],
        usage: { prompt_tokens: 10, completion_tokens: 5 },
      }),
    };
  };
}

const CREDIT = apiError(
  400,
  "400 Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.",
);

test("no credit on Anthropic: the turn is answered by Gemini, with the same persona", async () => {
  const calls = [];
  const reply = await chat.respond({
    history: [{ role: "user", content: "hi" }, { role: "agent", content: "hello" }],
    userMessage: "what's blocked?",
    context: CONTEXT,
    apiKey: "k",
    client: anthropicThat(CREDIT),
    fallbackKey: "g-key",
    fetchImpl: gemini(calls),
  });
  assert.equal(reply.text, "from gemini");
  assert.equal(reply.model, chat.FALLBACK_MODEL);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, chat.FALLBACK_URL);
  assert.equal(calls[0].auth, "Bearer g-key");
  const roles = calls[0].body.messages.map((m) => m.role);
  assert.deepEqual(roles, ["system", "user", "assistant", "user"]);
  assert.match(calls[0].body.messages[0].content, /You are the PO/);
});

test("Anthropic healthy: Gemini is never called", async () => {
  const calls = [];
  const reply = await chat.respond({
    history: [], userMessage: "hi", context: CONTEXT, apiKey: "k",
    client: anthropicThat(null), fallbackKey: "g-key", fetchImpl: gemini(calls),
  });
  assert.equal(reply.text, "from claude");
  assert.equal(calls.length, 0);
});

test("a request error that isn't an outage is not retried elsewhere", async () => {
  const calls = [];
  await assert.rejects(
    chat.respond({
      history: [], userMessage: "hi", context: CONTEXT, apiKey: "k",
      client: anthropicThat(apiError(400, "messages: roles must alternate")),
      fallbackKey: "g-key", fetchImpl: gemini(calls),
    }),
    /roles must alternate/,
  );
  assert.equal(calls.length, 0);
});

test("without a fallback key the original error surfaces", async () => {
  await assert.rejects(
    chat.respond({
      history: [], userMessage: "hi", context: CONTEXT, apiKey: "k",
      client: anthropicThat(CREDIT), fallbackKey: null,
    }),
    /credit balance/,
  );
});

test("a failing fallback says so", async () => {
  await assert.rejects(
    chat.respond({
      history: [], userMessage: "hi", context: CONTEXT, apiKey: "k",
      client: anthropicThat(CREDIT), fallbackKey: "g", fetchImpl: gemini([], { ok: false }),
    }),
    /fallback gemini-2\.5-flash failed: 429/,
  );
});

test("which failures count as an outage", () => {
  for (const s of [401, 402, 403, 429, 500, 503, 529]) {
    assert.equal(chat.isProviderOutage(apiError(s, "x")), true, String(s));
  }
  assert.equal(chat.isProviderOutage(CREDIT), true);
  assert.equal(chat.isProviderOutage(apiError(400, "bad request")), false);
  assert.equal(chat.isProviderOutage(apiError(404, "model not found")), false);
  assert.equal(chat.isProviderOutage({ name: "APIConnectionError", message: "Connection error." }), true);
});

test("the free tier is the founder's unless every workspace is allowed", () => {
  assert.equal(chat.freeFallbackAllowed(true, {}), true);
  assert.equal(chat.freeFallbackAllowed(false, {}), false);
  assert.equal(chat.freeFallbackAllowed(false, { MINIONS_CHAT_FREE_FALLBACK: "all" }), true);
  assert.equal(chat.fallbackKey({ MINIONS_SECRET_GEMINI_API_KEY: "a", GEMINI_API_KEY: "b" }), "a");
  assert.equal(chat.fallbackKey({ GEMINI_API_KEY: "b" }), "b");
  assert.equal(chat.fallbackKey({}), null);
});
