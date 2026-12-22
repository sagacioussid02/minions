process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Sprint pipeline view (#347 Phase 4): a card sits at the stage its own
// record reached — and a run that opened no PR (#410) sits in Blocked with
// its reason, never in a stage it did not reach.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    console,
    Promise,
    Map,
    Set,
    JSON,
    Number,
    Math,
    Array,
    Object,
    String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const pipeline = load("lib/sprint-pipeline.ts");

const card = (over = {}) => ({
  decision_id: "d1",
  project: "demo",
  decision_status: "pending",
  resolved_at: null,
  resolved_reason: null,
  pr_state: null,
  column: "awaiting_you",
  sprint_number: 4,
  summary: "Add the thing",
  pr_url: null,
  pr_number: null,
  ci_conclusion: null,
  review_status: "not_started",
  review_status_label: "Not started",
  crew_last_action: "Waiting for the owner.",
  ...over,
});

const NO_PR_ACTION =
  "The engineer run stopped and opened no PR: claim check failed twice; no PR opened: CI file missing. Fix the named claim or re-plan the task.";
const noPrCard = (over = {}) =>
  card({
    decision_status: "executed",
    column: "in_progress",
    review_status: "needs_operator",
    review_status_label: "No PR opened",
    crew_last_action: NO_PR_ACTION,
    ...over,
  });

test("each lifecycle column lands in its stage", () => {
  assert.equal(pipeline.pipelinePlacement(card()).stage, "proposed");
  assert.equal(pipeline.pipelinePlacement(card({ column: "backlog" })).stage, "proposed");
  assert.equal(
    pipeline.pipelinePlacement(card({ decision_status: "approved", column: "approved" })).stage,
    "approved",
  );
  assert.equal(
    pipeline.pipelinePlacement(
      card({
        decision_status: "approved",
        column: "in_progress",
        review_status_label: "In progress",
        crew_last_action: "Engineer crew at work.",
      }),
    ).stage,
    "building",
  );
  assert.equal(
    pipeline.pipelinePlacement(
      card({
        decision_status: "executed",
        column: "in_progress",
        pr_state: "open",
        pr_url: "https://x/pull/7",
        pr_number: 7,
        ci_conclusion: "pending",
        review_status_label: "CI running",
      }),
    ).stage,
    "pr_opened",
  );
  assert.equal(
    pipeline.pipelinePlacement(
      card({
        decision_status: "executed",
        column: "review",
        pr_state: "open",
        pr_url: "https://x/pull/7",
        pr_number: 7,
        ci_conclusion: "success",
        review_status_label: "In review",
      }),
    ).stage,
    "in_review",
  );
  assert.equal(
    pipeline.pipelinePlacement(
      card({
        decision_status: "executed",
        column: "done",
        pr_state: "merged",
        pr_url: "https://x/pull/7",
        pr_number: 7,
        review_status_label: "Merged",
      }),
    ).stage,
    "merged",
  );
});

test("a no-PR run is Blocked, with the recorded reason, from either column (#410)", () => {
  for (const column of ["in_progress", "review"]) {
    const p = pipeline.pipelinePlacement(noPrCard({ column }));
    assert.equal(p.stage, "blocked");
    assert.equal(p.reason, NO_PR_ACTION);
  }
});

test("the raw no-PR condition blocks even without the label, with a plain fallback reason", () => {
  const p = pipeline.pipelinePlacement(
    noPrCard({ review_status_label: "In progress", crew_last_action: "Engineer crew at work." }),
  );
  assert.equal(p.stage, "blocked");
  assert.match(p.reason, /stopped and opened no PR/);
  assert.match(p.reason, /Crew Jobs/);
});

test("a PR with a known CI result is never Blocked for lacking one", () => {
  const p = pipeline.pipelinePlacement(
    card({
      decision_status: "executed",
      column: "in_progress",
      pr_state: "open",
      pr_url: "https://x/pull/9",
      pr_number: 9,
      ci_conclusion: "failure",
      review_status_label: "Changes requested",
    }),
  );
  assert.equal(p.stage, "pr_opened");
});

test("rejected, expired and closed-unmerged sprints have no stage", () => {
  assert.equal(
    pipeline.pipelinePlacement(card({ decision_status: "rejected", column: "done" })).stage,
    null,
  );
  assert.equal(
    pipeline.pipelinePlacement(card({ decision_status: "timed_out", column: "done" })).stage,
    null,
  );
  assert.equal(
    pipeline.pipelinePlacement(
      card({
        decision_status: "executed",
        column: "done",
        pr_state: "closed",
        pr_url: "https://x/pull/3",
        pr_number: 3,
        review_status_label: "Closed",
      }),
    ).stage,
    null,
  );
});

test("groupPipeline places every card exactly once and keeps empty stages", () => {
  const cards = [
    card({ decision_id: "a" }),
    card({ decision_id: "b", decision_status: "executed", column: "done", pr_state: "merged", pr_url: "https://x/pull/1", pr_number: 1 }),
    noPrCard({ decision_id: "c" }),
    card({ decision_id: "d", decision_status: "rejected", column: "done" }),
  ];
  const g = pipeline.groupPipeline(cards);
  assert.equal(g.stages.proposed.length, 1);
  assert.equal(g.stages.merged.length, 1);
  assert.equal(g.stages.building.length, 0);
  assert.equal(g.blocked.length, 1);
  assert.equal(g.blocked[0].card.decision_id, "c");
  assert.equal(g.unplaced.length, 1);
  const placed =
    Object.values(g.stages).reduce((n, arr) => n + arr.length, 0) +
    g.blocked.length +
    g.unplaced.length;
  assert.equal(placed, cards.length);
  assert.deepEqual(
    JSON.parse(JSON.stringify(pipeline.PIPELINE_STAGES.map((s) => s.stage))),
    ["proposed", "approved", "building", "pr_opened", "in_review", "merged"],
  );
});

// ---------- the rendered board

const status = load("lib/sprint-status.ts", { "./time-format": load("lib/time-format.ts") });
const comp = load("components/sprint/SprintPipeline.tsx", {
  "@/lib/sprint-pipeline": pipeline,
  "@/lib/sprint-status": status,
  react: React,
});
const render = (cards) =>
  renderToStaticMarkup(React.createElement(comp.SprintPipeline, { cards }));

test("the pipeline renders all six stages with counts, even when empty", () => {
  const html = render([card()]);
  for (const stage of ["proposed", "approved", "building", "pr_opened", "in_review", "merged"]) {
    assert.match(html, new RegExp(`data-pipeline-stage="${stage}"`));
    assert.match(html, new RegExp(`data-stage-count="${stage}"`));
  }
  assert.match(html, /data-stage-count="proposed"[^>]*>1</);
  assert.match(html, /data-stage-count="merged"[^>]*>0</);
  // Empty stages say so, in the mock's honest words.
  assert.match(html, /the crew is idle, and this column says so/);
  assert.match(html, /A card only lands here when a real PR exists/);
  assert.ok(!/data-pipeline-blocked/.test(html), "no blocked strip when nothing is blocked");
  assert.ok(!/data-pipeline-unplaced/.test(html), "no unplaced note when every card is placed");
});

test("a blocked sprint renders in the strip with its reason in red, not in a stage", () => {
  const html = render([noPrCard()]);
  assert.match(html, /data-pipeline-blocked/);
  assert.match(html, /Blocked/);
  assert.match(html, /claim check failed twice/);
  assert.match(html, /data-stage-count="building"[^>]*>0</);
  assert.match(html, /data-stage-count="in_review"[^>]*>0</);
});

test("unplaced sprints are counted and named, never silently dropped", () => {
  const html = render([card({ decision_status: "rejected", column: "done" })]);
  assert.match(html, /data-pipeline-unplaced/);
  assert.match(html, /1 sprint not in the pipeline/);
  assert.match(html, /rejected, expired, or closed without merging/);
});
