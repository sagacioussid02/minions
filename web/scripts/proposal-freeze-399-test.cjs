/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #399: a proposal's text changed between reads. The condensed cards
// list the structured plan; the expanded Sprint view rendered the separately
// stored diff_or_plan markdown — two independently frozen artefacts that
// nothing tied together. The expanded body is now rendered FROM the
// structured plan, so both views are functions of the same frozen source.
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
    process: { env: {} },
    console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const schemas = load("lib/schemas.ts");
const inbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const proposal = load("lib/proposal-body.ts", {
  "./schemas": schemas,
  // A default import of JSON reads `.default` once transpiled.
  "./generated/project-settings-wording.json": { default: require("../lib/generated/project-settings-wording.json") },
});

// A Sprint-24-like stored pair: the structured plan is the clean, grounded
// 2-item plan; the stored markdown is a different synthesis that invents a
// Node stack and an admin area for a Python hello-world repo (the exact
// failure the owner read on Dec 16, 2026).
const STRUCTURED_PLAN = {
  goal: "Land baseline CI pipeline and update CONTRIBUTING.md to reference the live check",
  features: [
    {
      title: "Add baseline CI pipeline",
      rationale: "CI configured: no — every PR to date has merged with zero automated verification.",
      acceptance_criteria: "A .github/workflows/ci.yml exists on main and runs python hello.py on every PR.",
      estimated_effort: "s",
      suggested_owner_role: "engineer",
      subtasks: [],
      war_room_priority: null,
      origin: "instruction",
    },
    {
      title: "Update CONTRIBUTING.md to reference live CI check",
      rationale: "The shipped CONTRIBUTING.md describes a CI check that does not exist.",
      acceptance_criteria: "CONTRIBUTING.md on main accurately references the live CI check.",
      estimated_effort: "s",
      suggested_owner_role: "engineer",
      subtasks: [],
      war_room_priority: null,
      origin: "instruction",
    },
  ],
  bugs: [],
  tech_debt: [],
  ops: [],
  docs: [],
  risks: ["GitHub Actions minutes may be shared across the org."],
  discussion: ["All four voices ranked the same two items in the same order."],
};

const CONVERSATION = [
  "## Planning conversation",
  "_Recorded from the PO → Principal → Manager planning loop (crew task context)._",
  "",
  "**Product Owner → Principal Engineer**",
  "I scanned hello-minions for candidate feature, bug, chore, and tech-debt work.",
  "Grounding signals: stack=python; closed in 21d=1; merged in 21d=5",
].join("\n");

const DIVERGENT_MARKDOWN = [
  CONVERSATION,
  "",
  "---",
  "",
  "**Sprint goal:** Land baseline CI pipeline and update CONTRIBUTING.md to reference the live check",
  "",
  "### Features (9)",
  "- **Add baseline CI pipeline** [s] → engineer",
  "- **Add reusable workflow for shared CI steps** [s] → engineer",
  "- **Add npm scripts to standardise common tasks** [s] → engineer",
  "- **Add .nvmrc to pin the Node version** [s] → engineer",
  "- **Add basic authn for admin area** [s] → engineer",
  "- **Add audit trail for admin actions** [s] → engineer",
  "",
].join("\n");

const CARD = { structured_plan: STRUCTURED_PLAN, diff_or_plan: DIVERGENT_MARKDOWN };

test("the expanded body renders the structured plan, not the stored markdown", () => {
  const { body } = proposal.proposalBodyFor(CARD);
  assert.ok(body.includes("**Add baseline CI pipeline**"));
  assert.ok(body.includes("**Update CONTRIBUTING.md to reference live CI check**"));
  // Nothing the stored markdown invented may reach the owner.
  for (const invented of ["npm", ".nvmrc", "authn", "audit trail", "reusable workflow"]) {
    assert.ok(!body.includes(invented), `body must not contain ${invented}`);
  }
});

test("the expanded body is byte-identical on every read", () => {
  assert.equal(proposal.proposalBodyFor(CARD).body, proposal.proposalBodyFor(CARD).body);
  assert.equal(
    proposal.proposalBodyFor(CARD).conversation,
    proposal.proposalBodyFor(CARD).conversation,
  );
});

test("condensed and expanded views list exactly the same items", () => {
  const condensedTitles = inbox.planItemsOf(STRUCTURED_PLAN).map((i) => i.title);
  const { body } = proposal.proposalBodyFor(CARD);
  const expandedTitles = [...body.matchAll(/^- \*\*(.+?)\*\*/gm)].map((m) => m[1]);
  // JSON round-trip: the vm-loaded modules return their own realm's arrays.
  assert.deepEqual(JSON.parse(JSON.stringify(expandedTitles)), JSON.parse(JSON.stringify(condensedTitles)));
});

test("the planning conversation preamble survives, above the plan", () => {
  const { conversation, body } = proposal.proposalBodyFor(CARD);
  assert.ok(conversation.startsWith("## Planning conversation"));
  assert.ok(conversation.includes("stack=python"));
  assert.ok(!body.includes("## Planning conversation"));
});

test("the render mirrors the planner's markdown shape", () => {
  const { body } = proposal.proposalBodyFor(CARD);
  assert.ok(body.startsWith("**Sprint goal:** Land baseline CI pipeline"));
  assert.ok(body.includes("### Features (2)"));
  assert.ok(body.includes("- **Add baseline CI pipeline** [s] → engineer"));
  assert.ok(body.includes("  - _why_: CI configured: no"));
  assert.ok(body.includes("  - _done when_: A .github/workflows/ci.yml exists on main"));
  assert.ok(body.includes("### Risks"));
  assert.ok(body.includes("### Discussion"));
});

test("a decision with no structured plan keeps its stored markdown verbatim", () => {
  const legacy = { structured_plan: null, diff_or_plan: DIVERGENT_MARKDOWN };
  const { conversation, body } = proposal.proposalBodyFor(legacy);
  assert.equal(body, DIVERGENT_MARKDOWN);
  assert.equal(conversation, null);
});

// ten-sprint-plan task 7: the goal's source renders under the goal, as
// StructuredSprintPlan.render_markdown writes it (tests/test_plan_goal.py).
test("the proposal shows where the goal came from, like the Python render", () => {
  for (const [source, label] of [["owner", "Set by you"], ["confirmed", "Confirmed by you"]]) {
    const plan = schemas.StructuredSprintPlanSchema.parse({ goal: "G", goal_source: source, features: [{ title: "x" }] });
    const lines = proposal.renderStructuredPlanMarkdown(plan).split("\n");
    assert.equal(lines[0], "**Sprint goal:** G");
    assert.equal(lines[1], `_${label}_`);
  }
  const plain = schemas.StructuredSprintPlanSchema.parse({ goal: "G", features: [{ title: "x" }] });
  assert.equal(proposal.renderStructuredPlanMarkdown(plain).split("\n")[1], "");
  assert.equal(plain.goal_source, null);
  assert.equal(schemas.StructuredSprintPlanSchema.parse({ goal: "G", goal_source: "made_up" }).goal_source, null);
});

test("the Sprint board shows the goal's source chip", () => {
  const board = fs.readFileSync(path.join(__dirname, "..", "components/sprint/SprintBoard.tsx"), "utf8");
  assert.match(board, /<GoalSourceChip plan=\{card\.structured_plan\} \/>/);
  assert.match(board, /WORDS_FOR_GOALS\.goal_source/);
});
