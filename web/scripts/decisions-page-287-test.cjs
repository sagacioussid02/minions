/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #287 (part D): a tenant owner has one place for everything their
// crew is waiting on them for — sprint approvals, escalations, questions.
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
    exports: mod,
    Date,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

function marker(name) {
  function Marker(props) {
    return React.createElement("div", { "data-marker": name, "data-props": JSON.stringify(props ?? {}) });
  }
  Marker.displayName = `Marker(${name})`;
  return Marker;
}
function Link(p) {
  return React.createElement("a", { href: p.href, className: p.className }, p.children);
}
const link = { __esModule: true, default: Link };

const schemas = load("lib/schemas.ts");
const inbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const TID = "00000000-0000-0000-0000-000000000001";

function question(over) {
  return {
    id: "q1", project: "demo-site", asker_role: "product_owner", asker_agent_id: "po@demo-site",
    target_role: "owner", question: "Ship the pricing page first?", context: null,
    related_decision_id: null, related_pr_url: null, status: "asked",
    created_at: "2026-12-13T10:00:00.000Z", escalated_at: null, ...over,
  };
}

test("approvals read the tenant's pending, non-dry-run decisions", async () => {
  let seen = null;
  const db = async (strings, ...values) => {
    seen = { text: strings.join("?"), values };
    return [{ decision_id: "d7", project: "demo-site", summary: "Sprint 7", sprint_number: 7, risk: "low", created_at: new Date("2026-12-13T09:00:00Z") }];
  };
  const rows = await inbox.listPendingApprovals(db, TID);
  assert.match(seen.text, /tenant_id = \?::uuid AND status = 'pending'/);
  assert.match(seen.text, /NOT LIKE '%\[DRY RUN\]%'/);
  assert.deepEqual(seen.values, [TID]);
  assert.equal(rows[0].created_at, "2026-12-13T09:00:00.000Z");
});

test("an approval links to its project and sprint on the board", () => {
  assert.equal(inbox.approvalHref({ project: "demo-site", sprint_number: 7 }), "/hq/sprint?project=demo-site&sprint=7");
  assert.equal(inbox.approvalHref({ project: "my site", sprint_number: null }), "/hq/sprint?project=my%20site");
});

test("escalations are split out from ordinary questions", () => {
  const { escalations, questions } = inbox.splitQuestions([
    question({ id: "a" }),
    question({ id: "b", status: "escalated" }),
    question({ id: "c", status: "open" }),
  ]);
  assert.deepEqual(escalations.map((q) => q.id), ["b"]);
  assert.deepEqual(questions.map((q) => q.id), ["a", "c"]);
});

const waitingLib = load("lib/questions-waiting.ts");

function page(tenant, approvals, planning = [], waiting = waitingLib.NO_QUESTIONS) {
  return load("app/hq/decisions/page.tsx", {
    "next/link": link,
    "@/components/home/LaunchBriefNotice": load("components/home/LaunchBriefNotice.tsx", { "next/link": link }),
    "@/lib/job-queries": { tenantRitualStates: async () => planning },
    "@/components/decisions/CrewQuestions": { CrewQuestions: marker("crew-questions") },
    "@/lib/db": { sql: () => async () => [] },
    "@/lib/decisions-inbox": { ...inbox, listPendingApprovals: async () => approvals },
    "@/lib/tenant": { getCurrentTenant: async () => tenant },
    "@/lib/questions-waiting": { ...waitingLib, waitingQuestionCounts: async () => waiting },
  });
}

test("a tenant's Decisions page has approvals, then the crew's escalations and questions", async () => {
  const html = renderToStaticMarkup(
    await page({ tenant_id: TID, founder: false }, [
      { decision_id: "d7", project: "demo-site", summary: "Sprint 7: pricing page", sprint_number: 7, risk: "low", created_at: "2026-12-13T09:00:00.000Z" },
    ]).default(),
  );
  assert.match(html, /<h1[^>]*>Decisions<\/h1>/);
  assert.match(html, /id="approvals"[^>]*data-count="1"/);
  assert.match(html, /Sprint 7: pricing page/);
  assert.match(html, /href="\/hq\/sprint\?project=demo-site&amp;sprint=7"[^>]*>Review &amp; approve/);
  assert.match(html, /data-marker="crew-questions"/);
  assert.ok(html.indexOf('id="approvals"') < html.indexOf("crew-questions"));
});

test("an empty Decisions page says nothing is waiting", async () => {
  const html = renderToStaticMarkup(await page({ tenant_id: TID, founder: false }, []).default());
  assert.match(html, /No work waiting on your approval\./);
});

test("a dossier is a merge approval, not permission to start work", async () => {
  const dossier = { decision_id: "dossier-id", project: "demo-site", summary: "Merge the dossier", sprint_number: null, type: "dossier_merge" };
  const sprint = { decision_id: "sprint-id", project: "demo-site", summary: "Sprint 1 plan", sprint_number: 1 };
  const render = async (items) => renderToStaticMarkup(await page({ tenant_id: TID, founder: false }, items).default());
  const onlyDossier = await render([dossier]);
  assert.match(onlyDossier, /Dossier merge approvals<span[^>]*>1/);
  assert.match(onlyDossier, /Sprint and work approvals<span[^>]*>0/);
  assert.match(onlyDossier, /href="\/hq\/decisions\/dossier-id"[^>]*>Review dossier/);
  assert.match(onlyDossier, /can draft a sprint while you decide/);
  const both = await render([dossier, sprint]);
  assert.match(both, /Dossier merge approvals<span[^>]*>1/);
  assert.match(both, /Sprint and work approvals<span[^>]*>1/);
  assert.match(both, /href="\/hq\/sprint\?project=demo-site&amp;sprint=1"/);
  assert.doesNotMatch(await render([sprint]), /Dossier merge approvals/);
});

test("the founder's questions stay on the Operator page", async () => {
  const html = renderToStaticMarkup(await page({ tenant_id: TID, founder: true }, []).default());
  assert.doesNotMatch(html, /crew-questions/);
  assert.match(html, /href="\/admin#questions"/);
});

test("Decisions links a brief request separately from sprint approvals", async () => {
  const html = renderToStaticMarkup(await page({ tenant_id: TID, founder: false }, [], [
    { project: "trail", state: "launch_brief" },
  ]).default());
  assert.match(html, /First sprint planning needs a launch brief for trail/);
  assert.match(html, /href="\/hq#launch-setup"/);
  assert.match(html, /No work waiting on your approval\./);
});

function crewQuestions(data) {
  return load("components/decisions/CrewQuestions.tsx", {
    "@tanstack/react-query": { useQuery: () => ({ data, isError: false, isLoading: false }) },
    "@/components/crew/QuestionsInbox": { AnswerForm: marker("answer-form") },
    "@/lib/decisions-inbox": inbox,
    "@/lib/questions-waiting": waitingLib,
  });
}

test("escalations and questions each get a section with an answer form per item", () => {
  const m = crewQuestions({ questions: [question({ id: "a" }), question({ id: "b", status: "escalated" }), question({ id: "c" })] });
  const html = renderToStaticMarkup(React.createElement(m.CrewQuestions));
  assert.match(html, /id="escalations"[^>]*data-count="1"/);
  assert.match(html, /id="questions"[^>]*data-count="2"/);
  assert.equal((html.match(/data-marker="answer-form"/g) ?? []).length, 3);
  assert.ok(html.indexOf('id="escalations"') < html.indexOf('id="questions"'));
});

test("with nothing asked, both sections say so", () => {
  const html = renderToStaticMarkup(React.createElement(crewQuestions({ questions: [] }).CrewQuestions));
  assert.match(html, /Nothing escalated to you\./);
  assert.match(html, /No questions waiting on you\./);
});

test("Decisions is in the console nav for everyone", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "components/shell/ConsoleShell.tsx"), "utf8");
  assert.match(src, /\["\/hq\/decisions", "Decisions"\]/);
});

test("plan items carry the planner's origin stamp; unstamped stays unstamped (#347 Phase 2)", () => {
  const items = inbox.planItemsOf({
    goal: "g",
    features: [{ title: "Checkout fix", origin: "instruction" }],
    bugs: [{ title: "Crash on save", origin: "crew" }],
    ops: [{ title: "Rotate logs" }],
    tech_debt: [{ title: "Legacy parser", origin: "bogus" }],
  });
  // JSON round-trip: the items are built inside the vm realm.
  assert.deepEqual(
    JSON.parse(JSON.stringify(items.map((i) => [i.title, i.origin]))),
    [
      ["Checkout fix", "instruction"],
      ["Crash on save", "crew"],
      ["Legacy parser", null],
      ["Rotate logs", null],
    ],
  );
});

test("plan items: absent or unparseable plans yield no items, never a guess", () => {
  assert.equal(inbox.planItemsOf(null).length, 0);
  assert.equal(inbox.planItemsOf("not json").length, 0);
  assert.equal(inbox.planItemsOf({ nope: true }).length, 0);
});


// #789: one waiting count on Decisions, the same Home and the overlay show.
test("the founder's Decisions page says how many questions and merge requests wait", async () => {
  const html = renderToStaticMarkup(
    await page({ tenant_id: TID, founder: true }, [], [], { ...waitingLib.NO_QUESTIONS, total: 33, mergeRequests: 6 }).default(),
  );
  assert.match(html, /33 questions waiting on you · 6 merge requests waiting on you\./);
  // #804 (Dot): a pending prompt alone isn't proof a PR is ready to merge.
  assert.doesNotMatch(html, /ready (for you )?to merge/);
});

test("a tenant's Decisions headline is the server count, merge prompts apart", () => {
  const m = crewQuestions({
    questions: [
      question({ id: "a" }),
      question({ id: "m", kind: "merge_pr" }),
      question({ id: "b", status: "escalated" }),
    ],
    waiting: { ...waitingLib.NO_QUESTIONS, total: 2, mergeRequests: 1 },
    remaining: { questions: 0, merges: 0 },
  });
  const html = renderToStaticMarkup(React.createElement(m.CrewQuestions));
  assert.match(html, /data-waiting-total="2"/);
  assert.match(html, /2 questions waiting on you · 1 merge request waiting on you/);
  assert.match(html, /id="questions"[^>]*data-count="1"/);
  assert.match(html, /id="merge-requests"[^>]*data-count="1"/);
  assert.doesNotMatch(html, /showing the first|more waiting/);
});

test("Decisions says how many more of each kind wait past the first page and offers them (#804)", () => {
  const m = crewQuestions({
    questions: [
      question({ id: "a", cursor: "2026-12-30T00:00:00.000000Z|2026-12-01T00:00:00.000000Z|a" }),
      question({ id: "m", kind: "merge_pr", cursor: "infinity|2026-12-02T00:00:00.000000Z|m" }),
    ],
    waiting: { ...waitingLib.NO_QUESTIONS, total: 201, mergeRequests: 4 },
    remaining: { questions: 200, merges: 3 },
  });
  const html = renderToStaticMarkup(React.createElement(m.CrewQuestions));
  assert.match(html, /201 questions waiting on you · 4 merge requests waiting on you/);
  assert.match(html, /showing the first 1 question and 1 merge request/);
  assert.match(html, /id="questions"[\s\S]*data-remaining="200"[^>]*>200 more waiting\.[\s\S]*Show more/);
  assert.match(html, /id="merge-requests"[\s\S]*data-remaining="3"/);
});
