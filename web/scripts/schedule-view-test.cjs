process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// The Schedule page's views (openspec coming-up, task 3): grouping, the grid,
// filters, and what the page wires together.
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
    exports: mod, Date, console, Promise, Map, Set, JSON, Number, Math, Array, Object, String, URLSearchParams,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sv = load("lib/schedule-view.ts");
const NOW = Date.parse("2026-12-16T12:00:00Z");
const H = 3600000;
const at = (h) => new Date(NOW + h * H).toISOString();
const item = (over) => ({
  id: "x", kind: "ritual", title: "Standup", project: "demo", at: at(5), who: "crew",
  next: null, source: "the job queue", href: null, ...over,
});
const ids = (xs) => Array.from(xs.map((i) => i.id));

test("the agenda groups by UTC day with Today and Tomorrow named, and skips empty days", () => {
  const g = sv.agenda(
    [item({ id: "a", at: at(5) }), item({ id: "b", at: at(20) }), item({ id: "c", at: at(24 * 3 + 2) })],
    NOW,
  );
  assert.deepEqual(Array.from(g.days.map((d) => d.label)), ["Today · Wed Dec 16", "Tomorrow · Thu Dec 17", "Sat Dec 19"]);
  assert.deepEqual(Array.from(g.days.map((d) => d.key)), ["2026-12-16", "2026-12-17", "2026-12-19"]);
});

test("inside a day the owner's items come first, then by time", () => {
  const g = sv.agenda(
    [
      item({ id: "crew-early", at: at(1) }),
      item({ id: "owner-late", at: at(8), who: "owner", kind: "deadline" }),
      item({ id: "crew-late", at: at(6) }),
    ],
    NOW,
  );
  assert.deepEqual(ids(g.days[0].items), ["owner-late", "crew-early", "crew-late"]);
});

test("late items and items with no time sit apart from the days", () => {
  const g = sv.agenda(
    [
      item({ id: "late", kind: "overdue", at: at(-3) }),
      item({ id: "w", kind: "waiting", at: null, who: "owner" }),
      item({ id: "a", at: at(2) }),
    ],
    NOW,
  );
  assert.deepEqual(ids(g.overdue), ["late"]);
  assert.deepEqual(ids(g.waiting), ["w"]);
  assert.deepEqual(ids(g.days[0].items), ["a"]);
});

test("the grid has one cell per day, empty ones included, with today marked", () => {
  const grid = sv.weekGrid([item({ id: "a", at: at(2) }), item({ id: "b", at: at(24 * 5 + 1) })], NOW, 14);
  assert.equal(grid.length, 14);
  assert.equal(grid[0].today, true);
  assert.equal(grid[0].label, "Wed 16");
  assert.deepEqual(ids(grid[0].items), ["a"]);
  assert.deepEqual(ids(grid[5].items), ["b"]);
  assert.equal(grid.filter((d) => d.items.length === 0).length, 12);
});

test("the grid leaves late and undated items out, and drops items beyond its days", () => {
  const grid = sv.weekGrid(
    [item({ id: "late", kind: "overdue", at: at(-3) }), item({ id: "w", kind: "waiting", at: null }), item({ id: "far", at: at(24 * 20) })],
    NOW,
    14,
  );
  assert.equal(grid.reduce((n, d) => n + d.items.length, 0), 0);
});

test("the project filter keeps that project's items and the ones for every project", () => {
  const all = [item({ id: "d", project: "demo" }), item({ id: "o", project: "other" }), item({ id: "org", project: null })];
  assert.deepEqual(ids(sv.filterProject(all, "demo")), ["d", "org"]);
  assert.deepEqual(ids(sv.filterProject(all, null)), ["d", "o", "org"]);
  assert.deepEqual(Array.from(sv.projectsOf(all)), ["demo", "other"]);
});

test("view and project come from the URL only when they are real", () => {
  assert.equal(sv.parseView("week"), "week");
  assert.equal(sv.parseView("nonsense"), "agenda");
  assert.equal(sv.parseView(undefined), "agenda");
  assert.equal(sv.parseProject("demo", ["demo", "other"]), "demo");
  assert.equal(sv.parseProject("<script>", ["demo"]), null);
  assert.equal(sv.parseProject(["demo"], ["demo"]), null);
  assert.equal(sv.scheduleHref("agenda", null), "/hq/schedule");
  assert.equal(sv.scheduleHref("week", "demo"), "/hq/schedule?view=week&project=demo");
});

test("the page reads the same loader as Home over 14 days, shows the calendar placeholder, and is not in the sidebar", () => {
  const page = fs.readFileSync(path.join(__dirname, "..", "app/hq/schedule/page.tsx"), "utf8");
  assert.match(page, /const HORIZON_DAYS = 14/);
  assert.match(page, /loadUpcoming\(sql\(\), tenant, now, HORIZON_DAYS\)/);
  assert.match(page, /<CalendarComingSoon \/>/);
  assert.match(page, /data-schedule-state="error"/);
  const sidebar = fs.readFileSync(path.join(__dirname, "..", "components/sidebar/Sidebar.tsx"), "utf8");
  assert.ok(!/hq\/schedule/.test(sidebar), "the page stays unlinked until the owner has reviewed it");
  const homeCard = fs.readFileSync(path.join(__dirname, "..", "components/home/ComingUp.tsx"), "utf8");
  assert.ok(!/hq\/schedule/.test(homeCard));
});

test("the shared placeholder is still disabled, labelled and linkless", () => {
  const cron = load("lib/cron-schedule.ts", { "./time-format": load("lib/time-format.ts") });
  const up = load("lib/upcoming.ts", { "./cron-schedule": cron, "./time-format": load("lib/time-format.ts"), "./job-queries": {} });
  const comp = load("components/home/ComingUp.tsx", { "@/lib/cron-schedule": cron, "@/lib/upcoming": up, react: React });
  const out = renderToStaticMarkup(React.createElement(comp.CalendarComingSoon));
  assert.match(out, /disabled=""/);
  assert.match(out, /Coming soon/);
  assert.ok(!/href=|webcal|\.ics/.test(out));
});
