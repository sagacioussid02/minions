process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Coming up on Home (openspec coming-up, task 2): the card, its states, the
// calendar placeholder, and where it sits next to Activity.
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
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, console, Promise, Map, Set, JSON, Number, Math, Array, Object, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const cron = load("lib/cron-schedule.ts", { "./time-format": load("lib/time-format.ts") });
const up = load("lib/upcoming.ts", { "./cron-schedule": cron, "./time-format": load("lib/time-format.ts"), "./job-queries": {} });
const card = load("components/home/ComingUp.tsx", { "@/lib/cron-schedule": cron, "@/lib/upcoming": up, react: React });

const NOW = new Date("2026-12-16T12:00:00Z");
const H = 3600000;
const at = (h) => new Date(NOW.getTime() + h * H).toISOString();
const item = (over) => ({
  id: "x", kind: "ritual", title: "Standup", project: "demo", at: at(5), who: "crew",
  next: null, source: "the job queue", href: null, ...over,
});
const html = (result) => renderToStaticMarkup(React.createElement(card.ComingUp, { result, now: NOW }));

test("rows show who acts, the time in the viewer's local zone and what follows", () => {
  const out = html({
    items: [
      item({ id: "a", kind: "deadline", who: "owner", title: "The crew decides without you: Which?", at: at(40), next: "The crew decides; you can override it" }),
      item({ id: "b", next: "Standup notes in Meetings", href: "/hq/meetings" }),
    ],
    later: 0,
  });
  assert.match(out, /data-upcoming-who="owner"/);
  assert.match(out, />You</);
  assert.match(out, />Crew</);
  assert.match(out, /10:00 AM MST \(in 5h\)/);
  assert.match(out, /Then: Standup notes in Meetings/);
  assert.match(out, /href="\/hq\/meetings"/);
  assert.match(out, /title="From the job queue"/);
});

test("an overdue row says Late and carries its lateness in the title, not a future time", () => {
  const out = html({ items: [item({ kind: "overdue", title: "Standup was due 3h ago and hasn't run", at: at(-3) })], later: 0 });
  assert.match(out, />Late</);
  assert.match(out, /due 3h ago and hasn&#x27;t run/);
  assert.ok(!/UTC/.test(out), "no UTC times anywhere on the card");
});

test("a recurring check shows its interval and next run on one line", () => {
  const out = html({ items: [item({ kind: "check", title: "Site checks", every: "every 10 minutes", at: at(0.2) })], later: 0 });
  assert.match(out, /every 10 minutes, next /);
});

test("a waiting item shows how long, with no clock", () => {
  const out = html({ items: [item({ kind: "waiting", who: "owner", at: null, title: "Waiting on you: Sprint 4 proposal", source: "proposed 10h ago" })], later: 0 });
  assert.match(out, /proposed 10h ago/);
});

test("the card caps at 8 rows and counts what it leaves out", () => {
  const items = Array.from({ length: 12 }, (_, i) => item({ id: `i${i}`, at: at(i + 1) }));
  const out = html({ items, later: 2 });
  assert.equal((out.match(/data-upcoming-kind=/g) ?? []).length, 8);
  assert.match(out, /6 more later\./);
});

test("an empty schedule says so, and a failed read says it could not load", () => {
  assert.match(html({ items: [], later: 0 }), /data-upcoming-state="empty"[^>]*>Nothing is scheduled in the next 7 days\./);
  const failed = html(null);
  assert.match(failed, /data-upcoming-state="error"/);
  assert.match(failed, /Could not load what/);
  assert.ok(!/Nothing is scheduled/.test(failed));
});

test("the calendar control is disabled, labelled Coming soon, and has no link", () => {
  const out = html({ items: [], later: 0 });
  assert.match(out, /<button[^>]*disabled=""[^>]*aria-disabled="true"[^>]*>Add to your calendar<\/button>/);
  assert.match(out, /data-calendar-soon[^>]*>Coming soon</);
  const control = out.slice(out.indexOf("Add to your calendar") - 300, out.indexOf("Coming soon") + 60);
  assert.ok(!/href=|webcal|\.ics/.test(control));
});

test("Home puts Coming up beside Activity on wide screens and first on small ones, from one loader", () => {
  const home = fs.readFileSync(path.join(__dirname, "..", "app/hq/page.tsx"), "utf8");
  assert.match(home, /xl:grid-cols-\[minmax\(0,1fr\)_360px\]/);
  assert.match(home, /order-first[^"]*xl:order-last/);
  assert.match(home, /<ComingUp result=\{upcoming\} now=\{nowDate\} \/>/);
  // the meetings panel's Next line reads the same loader, not the older one
  assert.match(home, /const upcoming = await loadUpcoming\(/);
  assert.ok(!/loadUpcomingRituals/.test(home));
});

test("a standup countdown never announces next planning", () => {
  const out = html({ items: [item({ title: "Standup", at: at(5) }), item({ id: "p", title: "Sprint planning", at: at(9) })], later: 0 });
  assert.ok(!/Next planning/.test(out));
  assert.match(out, /Next scheduled event/);
  assert.match(out, /until Standup/);
});

test("an owner question deadline is labelled as a deadline, not a crew pass", () => {
  const out = html({ items: [item({ kind: "deadline", who: "owner", title: "Answer before it closes", at: at(1) })], later: 0 });
  assert.match(out, /Next deadline/);
  assert.match(out, /until Answer before it closes/);
});

test("recurring checks do not hide the next scheduled event beyond the visible row cap", () => {
  const checks = Array.from({ length: 8 }, (_, i) => item({ id: `check${i}`, kind: "check", title: "Review pass", at: at(i + 1) }));
  const out = html({ items: [...checks, item({ id: "plan", title: "Sprint planning", at: at(10) })], later: 0 });
  assert.match(out, /until Sprint planning/);
  assert.equal((out.match(/data-upcoming-kind=/g) ?? []).length, 8);
  assert.match(out, /1 more later/);
});
