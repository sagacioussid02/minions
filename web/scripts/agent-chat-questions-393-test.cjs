/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #393: persona chat context carries the live waiting-on-the-operator
// questions from the store, and those are the only question figures the
// persona may cite — scrum summaries count every question live across the
// crew, a different slice that once reached the operator as "18 open
// questions" over an empty inbox.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { TextDecoder, TextEncoder } = require("node:util");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, JSON, String, Number, Array, Error, Promise, TextEncoder, TextDecoder,
    process: { env: {} },
    console: { warn() {}, log() {}, error() {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const WAITING = {
  waiting: 2,
  questions: [
    { question: "Which flow ships first?", askerRole: "product_owner" },
    { question: "Raise the sandbox budget?", askerRole: "engineer" },
  ],
};

function loadContext(operatorQuestions) {
  return load("lib/agent-chat/context.ts", {
    "./repo": {
      latestMergedDossierMarkdown: async () => null,
      listLearningForAgent: async () => [],
      listRecentTranscripts: async () => [],
      listWaitingOperatorQuestions: async () => operatorQuestions,
      loadWorkState: async () => null,
      lookupDisplayName: async () => "Pavi",
    },
    "../queries": {
      getAgentProfile: async () => null,
      listActiveAgents: async () => [],
    },
    "./roster": { fallbackDisplayName: (role) => role },
  });
}

test("the section names the waiting questions and the citation rule", () => {
  const ctx = loadContext(WAITING);
  const section = ctx.operatorQuestionsSection(WAITING);
  assert.match(section, /2 questions are waiting on the operator/);
  assert.match(section, /"Which flow ships first\?" \(asked by product_owner\)/);
  assert.match(section, /"Raise the sandbox budget\?" \(asked by engineer\)/);
  assert.match(section, /only question figures you may cite/);
  assert.match(section, /must never be presented as waiting on the operator/);
});

test("zero waiting says so plainly, with the same citation rule", () => {
  const ctx = loadContext({ waiting: 0, questions: [] });
  const section = ctx.operatorQuestionsSection({ waiting: 0, questions: [] });
  assert.match(section, /No questions are waiting on the operator right now/);
  assert.match(section, /only question figures you may cite/);
});

test("an unreadable store yields no section, never an invented count", () => {
  const ctx = loadContext(null);
  assert.equal(ctx.operatorQuestionsSection(null), null);
});

test("buildAgentContext wires the store read into the context", async () => {
  const ctx = loadContext(WAITING);
  const built = await ctx.buildAgentContext({
    agentId: "product_owner@twin",
    role: "product_owner",
    project: "twin",
  });
  assert.equal(built.operatorQuestions.waiting, 2);
  assert.equal(built.operatorQuestions.questions.length, 2);
});

test("the rendered system prompt carries the section ahead of transcripts", () => {
  const context = loadContext(WAITING);
  const chat = load("lib/agent-chat/chat.ts", {
    "@anthropic-ai/sdk": function Anthropic() {},
    "./context": context,
  });
  const prompt = chat.renderSystemPrompt({
    persona: "You are Pavi.",
    role: "product_owner",
    displayName: "Pavi",
    project: "twin",
    dossierExcerpt: "",
    learning: [],
    transcriptSnippets: [
      { crew: "scrum", agent_role: "product_owner", content: "twin scrum: 18 open question(s)" },
    ],
    teammates: [],
    operatorQuestions: WAITING,
    coldStart: false,
    totalBytes: 0,
  });
  assert.match(prompt, /Questions waiting on the operator \(live from the questions store\)/);
  assert.match(prompt, /2 questions are waiting on the operator/);
  const sectionAt = prompt.indexOf("Questions waiting on the operator");
  const transcriptAt = prompt.indexOf("Recent work you and teammates produced");
  assert.ok(sectionAt !== -1 && transcriptAt !== -1 && sectionAt < transcriptAt);
});

// First-user test B1: Ask your crew said "No, nothing is broken right now"
// while the bug was fixed only in an unmerged PR with changes requested.
// The live work section gives it the facts, ahead of crew prose.
test("the live work section states open PRs, reviews and that unmerged work is not shipped", () => {
  const ctx = loadContext(null);
  const NOW = Date.parse("2026-12-23T12:00:00Z");
  const section = ctx.workStateSection({
    available: true,
    readAt: "2026-12-23T12:00:00Z",
    openPrCount: 1,
    openPrs: [
      {
        number: 5,
        title: "feat: implement --top N flag",
        ci: "success",
        crewReview: "changes_requested",
        githubReview: "changes_requested",
        lastSyncedAt: null,
      },
    ],
    sprintNumber: 2,
    taskTotal: 3,
    tasksByStatus: { queued: 2, review: 1 },
    openTaskCount: 3,
    openTasks: [{ title: "Fix countWords whitespace miscount", status: "queued" }],
  }, NOW);
  assert.match(section, /PR #5 "feat: implement --top N flag" \(open, not merged\)/);
  assert.match(section, /GitHub review: changes requested/);
  assert.match(section, /never read from GitHub \(may be out of date\)/);
  assert.match(section, /Sprint 2 has 3 tasks: 2 queued, 1 review/);
  assert.match(section, /1 of its 3 open tasks/);
  assert.match(section, /a bug fixed only in an unmerged PR is still broken/);
  assert.equal(ctx.workStateSection(null), null);
});

// Review of #602, finding 4: totals come from every row, samples say they
// are samples, sync times are shown, and an unreadable state says so.
test("the work section gives full totals and labels samples and sync age", () => {
  const ctx = loadContext(null);
  const NOW = Date.parse("2026-12-23T12:00:00Z");
  const section = ctx.workStateSection({
    available: true,
    readAt: "2026-12-23T11:59:30Z",
    openPrCount: 7,
    openPrs: [
      { number: 9, title: "a", ci: "success", crewReview: null, githubReview: null, lastSyncedAt: "2026-12-23T11:30:00Z" },
      { number: 8, title: "b", ci: "failure", crewReview: null, githubReview: null, lastSyncedAt: "2026-12-22T01:00:00Z" },
    ],
    sprintNumber: 4,
    taskTotal: 45,
    tasksByStatus: { done: 20, queued: 25 },
    openTaskCount: 25,
    openTasks: Array.from({ length: 20 }, (_, i) => ({ title: `t${i}`, status: "queued" })),
  }, NOW);
  assert.match(section, /7 crew pull requests are open; the 2 newest are listed/);
  assert.match(section, /Sprint 4 has 45 tasks: 20 done, 25 queued/);
  assert.match(section, /8 of its 25 open tasks/);
  assert.match(section, /last read from GitHub 30 minutes ago;?/);
  assert.match(section, /last read from GitHub 35 hours ago \(may be out of date\)/);
  assert.match(section, /These facts were read just now/);
});

test("an unreadable work state is said to be unavailable, not left out", () => {
  const ctx = loadContext(null);
  const section = ctx.workStateSection({ available: false, readAt: "2026-12-23T12:00:00Z" });
  assert.match(section, /could not be read just now/);
  assert.match(section, /say it is unavailable right now/);
});

test("the chat prompt carries the live work section", () => {
  const chat = fs.readFileSync(path.join(__dirname, "..", "lib/agent-chat/chat.ts"), "utf8");
  assert.match(chat, /workStateSection\(ctx\.workState\)/);
});
