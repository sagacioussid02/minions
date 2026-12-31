process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #243: Home leads with what needs the owner.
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
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, process: { env: {} }, console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const incidents = load("lib/incidents.ts", { "./time-format": load("lib/time-format.ts") });
const needs = load("lib/needs-you.ts", { "./cron-schedule": cron, "./incidents": incidents, "./time-format": load("lib/time-format.ts"), "./failure-events": load("lib/failure-events.ts"), "./questions-waiting": load("lib/questions-waiting.ts") });
const roles = load("lib/roles.ts");
const errors = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": errors });
const vocab = load("lib/vocabulary.ts");
const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
const strip = load("components/home/NeedsYouStrip.tsx", {
  "next/link": { __esModule: true, default: Link },
  "@/lib/activity-renderer": renderer,
  "@/lib/needs-you": needs,
  "@/lib/decisions-inbox": load("lib/decisions-inbox.ts", { "./schemas": load("lib/schemas.ts") }),
});
const NOW = new Date("2026-12-09T04:00:00Z");

test("the next run comes from the earliest queued job", () => {
  assert.deepEqual(
    JSON.parse(JSON.stringify(needs.nextRunFromJob({ kind: "scrum", project: "demo-site", run_at: "2026-12-10T07:10:00Z" }, NOW))),
    { label: "Scrum · demo-site", when: "Thu 12:10 AM MST (in 1d 3h)" },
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
  const out = strip.clip("1 validation error for QuestionRecord status Input should be open", 40);
  assert.ok(out.endsWith("…"));
  assert.doesNotMatch(out, /statu…$/);
  assert.equal(strip.clip("short", 40), "short");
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
        pending: [{ decision_id: "d7", project: "demo-site", summary: "Sprint 7 proposal for demo-site", sprint_number: 7 }],
        pendingTotal: 1,
        latestFailure: {
          id: 1, ts: NOW.toISOString(), event: "job_dead", project: "demo-site", role: null,
          decision_id: null, decision_summary: null, crew: "job:scrum", run_id: "r",
          error: "boom", payload: { kind: "scrum", attempt: 3, max_attempts: 3 },
        },
        nextRun: { label: "Scrum · demo-site", when: "Thu 12:10 AM MST (in 1d 3h)" },
      },
    }),
  );
  // The summary lives on the pinned card; the strip only points at it.
  assert.doesNotMatch(html, /Sprint 7 proposal for demo-site/);
  assert.match(html, /href="#pending-decision"/);
  assert.match(html, /Scrum for demo-site FAILED, out of retries/);
  assert.match(html, /href="\/hq\/crew#jobs"/);
  assert.match(html, /Thu 12:10 AM MST/);
});

test("an all-clear strip says so instead of rendering blanks", () => {
  const html = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: { pending: [], pendingTotal: 0, latestFailure: null, nextRun: null },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  assert.match(html, /Nothing waiting on you/);
  assert.match(html, /No unrecovered failures in the last 48 hours/);
  assert.match(html, /Nothing scheduled right now/);
});

test("Home reads as one feed: digest, pinned decision, events, then the rest", () => {
  const home = fs.readFileSync(path.join(__dirname, "../app/hq/page.tsx"), "utf8");
  const order = ["<AwayDigest", "<PendingDecisions", 'id="activity"', "{!alerting && needsStrip}", '<details className="group', "<Floor"]
    .map((s) => home.indexOf(s));
  assert.ok(order.every((i) => i > 0), "all sections present");
  assert.deepEqual([...order].sort((a, b) => a - b), order);
});

test("nothing in the feed is repeated in the sidebar", () => {
  const sidebar = fs.readFileSync(path.join(__dirname, "../components/sidebar/Sidebar.tsx"), "utf8");
  assert.doesNotMatch(sidebar, /GuidancePanel|QuestionsInbox/);
  const card = fs.readFileSync(path.join(__dirname, "../components/home/InstructionsCard.tsx"), "utf8");
  assert.doesNotMatch(card, /summary|plan_items/);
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

// question-deadlines D7: the owner sees questions waiting and the next deadline.
test("the questions line names the next PO decision and the high-risk drop", () => {
  const q = { total: 3, nextDecide: "2026-12-14T10:00:00Z", highRisk: 1, nextDrop: "2026-12-15T10:00:00Z" };
  const line = needs.questionsLine(q, NOW);
  assert.match(line, /^3 questions · the PO decides the next one /);
  assert.match(line, /1 high-risk drops /);
  assert.equal(needs.questionsLine({ ...q, nextDecide: "2026-12-01T00:00:00Z" }, NOW).includes("deciding one now"), true);
  assert.equal(needs.questionsLine({ total: 0, nextDecide: null, highRisk: 0, nextDrop: null }, NOW), null);
});

test("the strip links waiting questions to the inbox", () => {
  const html = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: {
        pending: [], pendingTotal: 0, latestFailure: null, nextRun: null,
        questions: { total: 2, nextDecide: null, highRisk: 0, nextDrop: null },
      },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  // #287 part D: a tenant owner answers on the Decisions page.
  assert.match(html, /href="\/hq\/decisions#questions"/);
  assert.match(html, /2 questions/);
  const inbox = fs.readFileSync(path.join(__dirname, "../components/decisions/CrewQuestions.tsx"), "utf8");
  assert.match(inbox, /id="questions"/);
});

test("Home says when owner emails are failing, until one gets through", () => {
  const base = {
    pending: [], pendingTotal: 0, latestFailure: null, nextRun: null,
    questions: { total: 0, next: null, dropped: 0 },
  };
  const failing = { summary: "Sprint 8 proposal for demo-site", at: "2026-12-08T05:00:00Z", detail: null };
  const tenantHtml = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, { data: { ...base, emailFailing: failing }, cost: { week_to_date_usd: 0, week_cap_usd: 25 } }),
  );
  assert.match(tenantHtml, /Emails aren(&#x27;|')t reaching you/);
  assert.match(tenantHtml, /Sprint 8 proposal for demo-site/);
  assert.match(tenantHtml, /href="\/hq\/decisions"/);
  assert.doesNotMatch(tenantHtml, /SMTP/);

  const founderHtml = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: { ...base, emailFailing: { ...failing, detail: "SMTP login dropped on 465 and 587" } },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  assert.match(founderHtml, /SMTP login dropped on 465 and 587/);

  const clear = renderToStaticMarkup(React.createElement(strip.NeedsYouStrip, { data: { ...base, emailFailing: null }, cost: { week_to_date_usd: 0, week_cap_usd: 25 } }));
  assert.doesNotMatch(clear, /Emails aren/);
});

test("a decided proposal's failed email is no longer the latest failure (#312)", async () => {
  const seen = [];
  const db = (strings, ...values) => {
    seen.push({ text: strings.join("?"), values });
    const p = Promise.resolve([]);
    return p;
  };
  await needs.loadNeedsYou(db, "tenant-a", false, NOW);
  const failure = seen.find((q) => /FROM activity_log al/.test(q.text));
  assert.ok(failure, "the latest-failure query ran");
  assert.match(failure.text, /al\.event = 'notification_failed'/);
  assert.match(failure.text, /d\.status <> 'pending'/);
  // The events, the job-recovery lookup (#415) and the decision lookup all stay
  // inside the tenant.
  assert.equal((failure.text.match(/tenant_id = \?::uuid/g) || []).length, 3);
  assert.deepEqual(failure.values.filter((v) => v === "tenant-a").length, 3);
});

test("the pinned card shows the plan, its origin tags and both actions", () => {
  const card = load("components/home/PendingDecisions.tsx", {
    "next/link": { __esModule: true, default: Link },
    "next/navigation": { useRouter: () => ({ refresh() {} }) },
    "@tanstack/react-query": {
      useQuery: ({ initialData }) => ({ data: initialData }),
      useMutation: () => ({ isPending: false, isSuccess: false, isError: false, mutate() {} }),
    },
    "@/lib/decisions-inbox": load("lib/decisions-inbox.ts", { "./schemas": load("lib/schemas.ts") }),
  });
  const item = {
    decision_id: "d7", project: "demo-site", summary: "Sprint 7 proposal for demo-site",
    sprint_number: 7, risk: "low", created_at: NOW.toISOString(),
    plan_items: [{ title: "Add CI", origin: "instruction" }, { title: "Fix typo", origin: "crew" }],
  };
  const render = (items, total) =>
    renderToStaticMarkup(
      React.createElement(card.PendingDecisions, { items, total, initialHeadline: { pending_approvals: total } }),
    );
  const html = render([item], 2);
  for (const text of ["Sprint 7 proposal", "your instruction", "crew found", "Approve", "Reject", "more waiting"]) {
    assert.ok(html.includes(text), text);
  }
  assert.match(html, /id="pending-decision"/);
  assert.equal(render([], 0), "");
});

test("a failure settled by the owner's decision is mentioned, not hidden as 'no failures' (#410)", () => {
  const data = { pending: [], pendingTotal: 0, latestFailure: null, nextRun: null };
  const html = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: { ...data, settledFailures: 2 },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  assert.match(html, /No open failures/);
  assert.match(html, /2 owner-email failures were logged/);
  assert.doesNotMatch(html, /No unrecovered failures in the last 48 hours/);
  const one = renderToStaticMarkup(
    React.createElement(strip.NeedsYouStrip, {
      data: { ...data, settledFailures: 1 },
      cost: { week_to_date_usd: 0, week_cap_usd: 25 },
    }),
  );
  assert.match(one, /1 owner-email failure was logged/);
});

test("#811: pending merge requests and the shared PR approval tally are separate on Home", () => {
  const q = { total: 33, nextDecide: null, highRisk: 0, nextDrop: null, readyToMerge: 6, mergeRequests: 6 };
  const html = renderToStaticMarkup(React.createElement(strip.NeedsYouStrip, {
    data: { pending: [], pendingTotal: 0, latestFailure: null, nextRun: null, questions: q },
    prApprovalLine: "4 crew-approved PRs (recorded) · 1 with a matching reviewed head and recent recorded green checks",
  }));
  assert.match(html, /6 merge requests/);
  assert.match(html, /4 crew-approved PRs \(recorded\) · 1 with a matching reviewed head and recent recorded green checks/);
  assert.match(html, /href="\/hq\/prs"/);
  assert.doesNotMatch(html, /6 PRs ready/);
  const home = fs.readFileSync(path.join(__dirname, "../app/hq/page.tsx"), "utf8");
  assert.match(home, /openPrApprovalLine\(await openPrs\)/);
});

test("#811: legacy sync outcomes display as processed records, not open PRs", () => {
  const event = {
    id: 1, ts: NOW.toISOString(), event: "job_succeeded", project: null, role: null,
    decision_id: null, decision_summary: null, crew: "job:pr_sync", run_id: "r",
    error: null, payload: { kind: "pr_sync", outcome: "synced 13 PRs: 4 changed" },
  };
  assert.match(renderer.describe(event), /processed 13 PR sync records \(open and closed\): 4 changed/);
  assert.doesNotMatch(renderer.describe(event), /synced 13 PRs/);
  // Only old PR-sync outcomes change; do not rewrite other historical prose.
  assert.match(renderer.describe({...event, payload: {...event.payload, kind: "scrum"}}), /synced 13 PRs/);
});
