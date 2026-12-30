process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #287 (parts A + C): one Crew design for everyone, and the platform
// operator's workflows on their own founder-only Operator page. The
// founder's "Questions for you" moves there; a tenant owner still answers
// their crew on the Crew page until tenants get their own decisions surface.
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
const link = { __esModule: true, default: (p) => React.createElement("a", { href: p.href, className: p.className, "data-operator-card": p["data-operator-card"] }, p.children) };
class Redirect extends Error {}
const navigation = { redirect: (to) => { throw new Redirect(to); }, usePathname: () => "/admin/incidents" };

const FOUNDER = { tenant_id: "f-1", founder: true };
const TENANT = { tenant_id: "t-1", founder: false };

function crewPage(tenant, jobsSeen, planning = []) {
  return load("app/hq/crew/page.tsx", {
    "@/components/home/LaunchBriefNotice": load("components/home/LaunchBriefNotice.tsx", { "next/link": link }),
    "@/components/crew/CrewBoard": { CrewBoard: marker("crew-board") },
    "@/components/crew/QuestionsInbox": { QuestionsInbox: marker("questions-inbox") },
    "@/components/crew/JobsPanel": { JobsPanel: marker("jobs-panel") },
    "@/lib/crew-dashboard": { loadCrewDashboard: async () => ({ projects: [], shared: [], slots_used_this_week: 0 }) },
    "@/lib/cron-schedule": { describeScheduleFor: () => "21:15 UTC (in 2h)", CRON_SCHEDULES: { weekly: {}, scrum: {} } },
    "@/lib/db": { sql: () => async () => [] },
    "@/lib/job-queries": {
      describeRitualStates: () => "not queued yet",
      tenantRitualStates: async (_db, _tid, kind) => kind === 'weekly_planning' ? planning : [],
      describeRitualState: () => "waiting for you to add a launch brief",
      recentJobs: async (_db, tid) => { jobsSeen.push(tid); return []; },
      // RCA-2 R6: the page also reads the whole-queue header counts.
      jobQueueCounts: async () => ({ all: 0 }),
    },
    "@/lib/tenant": { getCurrentTenant: async () => tenant },
    "@/components/war-room/DeclareWarRoomForm": { DeclareWarRoomForm: marker("declare-war-room") },
    "@/components/war-room/ParkingLot": { ParkingLot: marker("parking-lot") },
    "@/lib/war-room": {
      getLiveWarRoom: async () => null,
      warRoomProjects: async () => [],
      getParkingLot: async () => null,
    },
  });
}

test("the founder's Crew page is the tenant layout: no questions inbox, jobs shown", async () => {
  const seen = [];
  const html = renderToStaticMarkup(await crewPage(FOUNDER, seen).default());
  assert.doesNotMatch(html, /questions-inbox/, "the founder answers questions on the Operator page");
  assert.match(html, /crew-board/);
  assert.match(html, /jobs-panel/);
  assert.deepEqual(seen, ["f-1"], "the founder's job history is read too");
});

test("a tenant's Crew page is the same design; their questions are on Decisions (part D)", async () => {
  const seen = [];
  const html = renderToStaticMarkup(await crewPage(TENANT, seen).default());
  assert.doesNotMatch(html, /questions-inbox/);
  assert.match(html, /crew-board/);
  assert.match(html, /jobs-panel/);
  assert.deepEqual(seen, ["t-1"]);
});

test("Crew names a skipped first plan's owner action and links to the brief", async () => {
  const state = [{ project: "trail", state: "launch_brief" }];
  const html = renderToStaticMarkup(await crewPage(TENANT, [], state).default());
  assert.match(html, /First sprint planning needs a launch brief for trail/);
  assert.match(html, /href="\/hq#launch-setup"/);
  assert.match(html, /waiting for you to add a launch brief/);
  const founder = renderToStaticMarkup(await crewPage(FOUNDER, [], state).default());
  assert.doesNotMatch(founder, /Add a launch brief/);
});

function operatorPage(tenant, incidents) {
  return load("app/admin/page.tsx", {
    "next/link": link,
    "next/navigation": navigation,
    "@/components/crew/QuestionsInbox": { QuestionsInbox: marker("questions-inbox") },
    "@/lib/db": { sql: () => async () => [] },
    "@/lib/ops-health": { readOpsHealth: async () => ({ incidents }) },
    "@/lib/tenant": { getCurrentTenant: async () => tenant },
  });
}

test("the Operator page holds the questions inbox and the platform surfaces", async () => {
  const html = renderToStaticMarkup(
    await operatorPage(FOUNDER, [{ status: "open" }, { status: "resolved" }, { status: "fixing" }]).default(),
  );
  assert.match(html, /<h1[^>]*>Operator<\/h1>/);
  assert.match(html, /data-marker="questions-inbox" data-props="\{&quot;showEmpty&quot;:true\}"/);
  assert.match(html, /href="\/admin\/incidents"[^>]*data-operator-card="Incidents"/);
  assert.match(html, /2 open incidents\./);
  assert.match(html, /href="\/admin\/github-app"/);
});

test("no open incidents reads plainly", async () => {
  const html = renderToStaticMarkup(await operatorPage(FOUNDER, [{ status: "resolved" }]).default());
  assert.match(html, /No open incidents\./);
});

test("a tenant owner is sent back to HQ from the Operator page and its layout", async () => {
  await assert.rejects(operatorPage(TENANT, []).default(), (e) => e instanceof Redirect && e.message === "/hq");
  const layout = load("app/admin/layout.tsx", {
    "next/navigation": navigation,
    "@/components/shell/ConsoleShell": { ConsoleShell: marker("shell") },
    "@/lib/tenant": { getCurrentTenant: async () => TENANT },
    "@/components/war-room/WarRoomSlot": { WarRoomSlot: () => null },
  });
  await assert.rejects(layout.default({ children: null }), (e) => e instanceof Redirect && e.message === "/hq");
});

test("the Operator pages keep the console header", async () => {
  const layout = load("app/admin/layout.tsx", {
    "next/navigation": navigation,
    "@/components/shell/ConsoleShell": { ConsoleShell: marker("shell") },
    "@/lib/tenant": { getCurrentTenant: async () => FOUNDER },
    "@/components/war-room/WarRoomSlot": { WarRoomSlot: () => null },
  });
  const html = renderToStaticMarkup(await layout.default({ children: React.createElement("p", null, "page") }));
  assert.match(html, /data-marker="shell" data-props="\{&quot;isFounder&quot;:true\}"/);
  assert.match(html, /<p>page<\/p>/);
});

test("the founder's nav has one Operator entry, active on every /admin page", () => {
  const shell = load("components/shell/ConsoleShell.tsx", {
    "@clerk/nextjs": { UserButton: () => null },
    "next/link": link,
    "next/navigation": navigation,
    "@/components/HeartbeatDot": { HeartbeatDot: () => null },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(shell.OPERATOR_NAV)), ["/admin", "Operator"]);
  assert.equal(shell.isActive("/admin", "/admin/incidents"), true);
  assert.equal(shell.isActive("/admin", "/admin"), true);
  const founderNav = renderToStaticMarkup(React.createElement(shell.ConsoleShell, { isFounder: true }));
  assert.match(founderNav, /href="\/admin"/);
  assert.doesNotMatch(founderNav, /GitHub App/);
  const tenantNav = renderToStaticMarkup(React.createElement(shell.ConsoleShell, { isFounder: false }));
  assert.doesNotMatch(tenantNav, /href="\/admin/);
});

test("Home's questions tile points each viewer at their inbox", () => {
  // Only the pure helper is exercised; its module's other imports are inert.
  const needs = load("lib/needs-you.ts", { "./failure-events": load("lib/failure-events.ts"), "./cron-schedule": {}, "./incidents": {}, "./time-format": load("lib/time-format.ts"), "./questions-waiting": load("lib/questions-waiting.ts") });
  assert.equal(needs.questionsInboxHref(true), "/admin#questions");
  assert.equal(needs.questionsInboxHref(false), "/hq/decisions#questions");
  const home = fs.readFileSync(path.join(__dirname, "..", "app/hq/page.tsx"), "utf8");
  assert.match(home, /questionsHref=\{questionsInboxHref\(tenant\.founder\)\}/);
});

test("the inbox shows an empty state on the Operator page, and hides elsewhere", () => {
  const inbox = (data) =>
    load("components/crew/QuestionsInbox.tsx", {
    "@/lib/time-format": load("lib/time-format.ts"),
    "@/lib/kickoff-question": load("lib/kickoff-question.ts"),
    "@/lib/decisions-inbox": load("lib/decisions-inbox.ts", {
      "./schemas": load("lib/schemas.ts"),
    }),
    "@/lib/question-asker": load("lib/question-asker.ts", {
      "./generated/role-teams.json": { default: require("../lib/generated/role-teams.json") },
    }),
      "next/link": link,
      "@tanstack/react-query": {
        useQuery: () => ({ data, isError: false, isLoading: false }),
        useMutation: () => ({ mutate: () => {}, isPending: false }),
        useQueryClient: () => ({ invalidateQueries: () => {} }),
      },
    });
  const m = inbox({ questions: [] });
  assert.equal(renderToStaticMarkup(React.createElement(m.QuestionsInbox)), "");
  const shown = renderToStaticMarkup(React.createElement(m.QuestionsInbox, { showEmpty: true }));
  assert.match(shown, /id="questions"/);
  assert.match(shown, /No questions waiting on you\./);
});
