process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// self-healing-ops D8: the affected tenant is told plainly; nobody else is.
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
    exports: mod, Date, Map, Set, Math, String, process: { env: {} }, console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const timeFormat = load("lib/time-format.ts");
const inc = load("lib/incidents.ts", { "./time-format": timeFormat });
const NOW = new Date("2026-12-10T20:00:00Z");
const TENANT_A = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10";
const TENANT_B = "7b2c9e14-6a3d-4f81-b0c2-9e5d1a7f3c28";
const INCIDENT = "3bce2cd1-5d4e-4440-b6b8-504af6e0e572";
const plain = (v) => JSON.parse(JSON.stringify(v));

function row(o = {}) {
  return {
    incident: INCIDENT, kind: "pr_sync", project: "demo-site",
    since: new Date("2026-12-10T04:36:00Z"), until: new Date("2026-12-10T19:40:00Z"),
    status: "open", resolved_at: null, ...o,
  };
}

// An in-memory incident_impacts + incidents pair, filtered the way the SQL is.
function fakeDb(impacts, incidents) {
  const calls = [];
  const db = async (strings, ...values) => {
    calls.push({ q: strings.join("?"), values });
    const tenant = values[0];
    const cutoff = values[1];
    return impacts
      .filter((x) => x.tenant_id === tenant)
      .map((x) => ({ x, i: incidents[x.incident_id] }))
      .filter(({ i }) => i.status !== "resolved" || i.resolved_at > cutoff)
      .map(({ x, i }) => ({
        incident: x.incident_id, kind: x.kind, project: x.project || null,
        since: x.first_seen, until: x.last_seen, status: i.status, resolved_at: i.resolved_at,
      }));
  };
  return { db, calls };
}

test("the affected tenant reads what's failing, since when, and that we're on it", () => {
  assert.deepEqual(plain(inc.platformNotes([row()], NOW)), [
    { tone: "danger", text: "PR sync for demo-site has been failing since Dec 9, 9:36 PM MST. We're on it." },
  ]);
});

test("one incident's kinds on one project read as one sentence", () => {
  const notes = inc.platformNotes([row(), row({ kind: "scrum", since: new Date("2026-12-10T05:01:00Z") })], NOW);
  assert.deepEqual(plain(notes), [
    { tone: "danger", text: "PR sync and scrum for demo-site have been failing since Dec 9, 9:36 PM MST. We're on it." },
  ]);
});

test("a project-less job and an earlier day read naturally", () => {
  const notes = inc.platformNotes([row({ project: null, since: new Date("2026-12-08T22:10:00Z") })], NOW);
  assert.equal(notes[0].text, "PR sync has been failing since Dec 8, 3:10 PM MST. We're on it.");
});

test("a resolved incident reads as fixed for 24 hours, then goes", () => {
  const resolved = row({ status: "resolved", resolved_at: new Date("2026-12-10T19:00:00Z") });
  assert.deepEqual(plain(inc.platformNotes([resolved], NOW)), [
    { tone: "ok", text: "Fixed: PR sync for demo-site is working again (failing from Dec 9, 9:36 PM MST to 12:40 PM MST)." },
  ]);
  const later = new Date("2026-12-11T19:30:00Z");
  assert.deepEqual(plain(inc.platformNotes([resolved], later)), []);
});

test("an open incident gone quiet says so instead of 'failing'", () => {
  const quiet = row({ until: new Date("2026-12-10T18:53:00Z") }); // #269: fixed at 18:53, still open
  assert.deepEqual(plain(inc.platformNotes([quiet], NOW)), [
    {
      tone: "watch",
      text: "PR sync for demo-site failed from Dec 9, 9:36 PM MST to 11:53 AM MST and has had no failures since. We're keeping an eye on it.",
    },
  ]);
});

test("unknown job kinds never leak their internal name", () => {
  const notes = inc.platformNotes([row({ kind: "internal_thing_v2" })], NOW);
  assert.match(notes[0].text, /^Background jobs for demo-site have been failing/);
  assert.doesNotMatch(notes[0].text, /internal_thing/);
});

test("tenant A sees its impact; tenant B sees nothing about it", async () => {
  const impacts = [
    { incident_id: INCIDENT, tenant_id: TENANT_A, project: "demo-site", kind: "pr_sync",
      first_seen: new Date("2026-12-10T04:36:00Z"), last_seen: new Date("2026-12-10T19:40:00Z") },
  ];
  const incidents = { [INCIDENT]: { status: "open", resolved_at: null } };
  const a = fakeDb(impacts, incidents);
  const notesA = await inc.loadPlatformNotes(a.db, TENANT_A, NOW);
  assert.equal(notesA.length, 1);
  const b = fakeDb(impacts, incidents);
  assert.deepEqual(plain(await inc.loadPlatformNotes(b.db, TENANT_B, NOW)), []);
  // The query itself is filtered by the caller's tenant.
  assert.match(a.calls[0].q, /WHERE x\.tenant_id = \?::uuid/);
  assert.equal(a.calls[0].values[0], TENANT_A);
});

test("the note carries no incident internals", async () => {
  const impacts = [
    { incident_id: INCIDENT, tenant_id: TENANT_A, project: "demo-site", kind: "pr_sync",
      first_seen: new Date("2026-12-10T04:36:00Z"), last_seen: new Date("2026-12-10T18:53:00Z") },
  ];
  const { db, calls } = fakeDb(impacts, { [INCIDENT]: { status: "open", resolved_at: null } });
  const text = JSON.stringify(await inc.loadPlatformNotes(db, TENANT_A, NOW));
  for (const internal of [INCIDENT, "3bce2cd1", "severity", "high", "signature", "manifest", TENANT_A]) {
    assert.ok(!text.includes(internal), internal);
  }
  // Only status columns come from incidents: no summary, severity or signature.
  assert.doesNotMatch(calls[0].q, /i\.(summary|severity|signature|signatures)/);
});

test("Home shows the note above the tiles, and nothing when there is none", () => {
  const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
  const strip = load("components/home/NeedsYouStrip.tsx", {
    "next/link": { __esModule: true, default: Link },
    "@/lib/activity-renderer": { describe: () => "" },
    "@/lib/needs-you": { failureHref: () => "#" },
    "@/lib/decisions-inbox": { approvalHref: () => "#" },
  });
  const base = { pending: [], pendingTotal: 0, latestFailure: null, nextRun: null };
  const cost = { week_to_date_usd: 0, week_cap_usd: 25 };
  const notes = inc.platformNotes([row()], NOW);
  const html = renderToStaticMarkup(React.createElement(strip.NeedsYouStrip, { data: { ...base, platform: notes }, cost }));
  assert.match(html, /role="status"/);
  assert.match(html, /PR sync for demo-site has been failing since Dec 9, 9:36 PM MST\. We(&#x27;|')re on it\./);
  assert.ok(html.indexOf('role="status"') < html.indexOf("Waiting on your approval"));
  const quiet = renderToStaticMarkup(React.createElement(strip.NeedsYouStrip, { data: { ...base, platform: [] }, cost }));
  assert.doesNotMatch(quiet, /role="status"/);
});
