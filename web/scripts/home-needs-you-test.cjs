/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #243: Home leads with what needs the owner.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const { withHumanize } = require("./humanize-module.cjs");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, process: { env: {} }, console,
    require: (name) => (name in imports ? imports[name] : withHumanize(name, require)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const needs = load("lib/needs-you.ts", { "./cron-schedule": cron });
const roles = load("lib/roles.ts");
const renderer = load("lib/activity-renderer.ts", { "./roles": roles });
const vocab = load("lib/vocabulary.ts");
const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
const strip = load("components/home/NeedsYouStrip.tsx", {
  "next/link": { __esModule: true, default: Link },
  "@/lib/activity-renderer": renderer,
  "@/lib/needs-you": needs,
});
const NOW = new Date("2026-12-09T04:00:00Z");

test("the next run comes from the earliest queued job", () => {
  assert.deepEqual(
    JSON.parse(JSON.stringify(needs.nextRunFromJob({ kind: "scrum", project: "hello-minions", run_at: "2026-12-10T07:10:00Z" }, NOW))),
    { label: "Scrum · hello-minions", when: "Thu 07:10 UTC (in 1d 3h)" },
  );
  assert.equal(needs.nextRunFromJob({ kind: "pr_sync", project: null, run_at: "2026-12-09T03:55:00Z" }, NOW).when, "due now");
  assert.equal(needs.nextRunFromJob(null, NOW), null);
});

test("a failure links to where the owner can act on it", () => {
  assert.equal(needs.failureHref({ event: "job_dead" }), "/hq/crew#jobs");
  assert.equal(needs.failureHref({ event: "notification_failed" }), "/hq/sprint");
  assert.equal(needs.failureHref({ event: "crew_failed" }), "/hq#activity");
});

test("text is clipped at a word boundary, never mid-word", () => {
  const { clip } = require("./humanize-module.cjs").humanize();
  const out = clip("1 validation error for QuestionRecord status Input should be open", 40);
  assert.ok(out.endsWith("…"));
  assert.doesNotMatch(out, /statu…$/);
  assert.equal(clip("short", 40), "short");
});

test("pods never show a raw event name as prose", () => {
  assert.equal(vocab.eventPhrase("crew_finished"), "finished a run");
  assert.equal(vocab.eventPhrase("some_new_event"), "some new event");
  assert.equal(vocab.eventPhrase(null), "idle");
});

test("the strip shows approvals, the latest failure, the next run and spend", () => {
  const html = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: {
        pending: [{ decision_id: "d7", project: "hello-minions", summary: "Sprint 7 proposal for hello-minions", sprint_number: 7 }],
        pendingTotal: 1,
        latestFailure: {
          id: 1, ts: NOW.toISOString(), event: "job_dead", project: "hello-minions", role: null,
          decision_id: null, decision_summary: null, crew: "job:scrum", run_id: "r",
          error: "boom", payload: { kind: "scrum", attempt: 3, max_attempts: 3 },
        },
        nextRun: { label: "Scrum · hello-minions", when: "Thu 07:10 UTC (in 1d 3h)" },
      },
      cost: { week_to_date_usd: 1.25, week_cap_usd: 25 },
    }),
  );
  assert.match(html, /Sprint 7 proposal for hello-minions/);
  assert.match(html, /Scrum for hello-minions FAILED, out of retries/);
  assert.match(html, /href="\/hq\/crew#jobs"/);
  assert.match(html, /Thu 07:10 UTC/);
  assert.match(html, /\$1\.25/);
});

test("an all-clear strip says so instead of rendering blanks", () => {
  const html = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: { pending: [], pendingTotal: 0, latestFailure: null, nextRun: null },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  assert.match(html, /Nothing waiting on you/);
  assert.match(html, /No failures in the last 48 hours/);
  assert.match(html, /Nothing scheduled right now/);
});

test("Home leads with the strip, then activity; the crew roster folds away", () => {
  const home = fs.readFileSync(path.join(__dirname, "../app/hq/page.tsx"), "utf8");
  const order = ["<NeedsYouStrip", 'id="activity"', "<details", "<Floor"].map((s) => home.indexOf(s));
  assert.ok(order.every((i) => i > 0), "all sections present");
  assert.deepEqual([...order].sort((a, b) => a - b), order, "strip, activity, then the folded roster");
});

test("the guidance box grows with the instruction", () => {
  const source = fs.readFileSync(path.join(__dirname, "../components/crew/GuidancePanel.tsx"), "utf8");
  const fn = source.slice(source.indexOf("export function guidanceRows"));
  const compiled = ts.transpileModule(fn, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, { exports: mod });
  assert.equal(mod.guidanceRows(""), 3);
  assert.equal(mod.guidanceRows("x".repeat(48 * 8)), 8);
  assert.equal(mod.guidanceRows("x".repeat(4000)), 16);
});

test("the spend disclaimer appears once", () => {
  const sidebar = fs.readFileSync(path.join(__dirname, "../components/sidebar/Sidebar.tsx"), "utf8");
  assert.equal((sidebar.match(/may be incomplete/g) || []).length, 1);
});
