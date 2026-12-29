process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #287 (part B): Meetings shows what happens next — each project's
// upcoming planning and scrum from the rows the Crew banner reads — and
// every meeting card says when the ritual ran.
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

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const ep = load("lib/error-presentation.ts");
const jq = load("lib/job-queries.ts", { "./cron-schedule": cron, "./error-presentation": ep });
const up = load("lib/upcoming-rituals.ts", { "./cron-schedule": cron, "./job-queries": jq, "./time-format": load("lib/time-format.ts") });
const view = load("components/meetings/UpcomingRituals.tsx");

const NOW = new Date("2026-12-14T12:00:00Z"); // a Monday
const plain = (v) => JSON.parse(JSON.stringify(v));

test("tenant rituals list per project, queued runs first and soonest first", () => {
  const rows = up.upcomingFromStates(
    [
      {
        kind: "weekly_planning",
        states: [
          { project: "demo-site", state: "waiting", sprint: 7 },
          { project: "docs-site", state: "scheduled", runAt: "2026-12-15T00:01:00.000Z" },
        ],
      },
      {
        kind: "scrum",
        states: [
          { project: "demo-site", state: "scheduled", runAt: "2026-12-14T23:53:00.000Z" },
          { project: "docs-site", state: "running", runAt: "2026-12-14T11:58:00.000Z" },
        ],
      },
    ],
    NOW,
  );
  assert.deepEqual(
    plain(rows.map((r) => [r.label, r.project, r.when])),
    [
      ["Scrum", "docs-site", "running now"],
      ["Scrum", "demo-site", "4:53 PM MST (in 11h 53m)"],
      ["Sprint planning", "docs-site", "5:01 PM MST (in 12h 1m)"],
      ["Sprint planning", "demo-site", "waiting on your approval of Sprint 7"],
    ],
  );
});

test("the tenant loader reads the queue's pending planning and scrum rows", async () => {
  const kinds = [];
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    assert.match(text, /jobs\.status IN \('pending', 'running'\)/);
    kinds.push(values[0]);
    return [{ project: "demo-site", status: "pending", run_at: new Date("2026-12-14T23:53:00Z"), pending_sprint: null, in_flight_sprint: null }];
  };
  const rows = await up.loadUpcomingRituals(db, { tenant_id: "t1", founder: false }, NOW);
  assert.deepEqual(plain(kinds.sort()), ["scrum", "weekly_planning"]);
  assert.equal(rows.length, 2);
  assert.ok(rows.every((r) => r.runAt === "2026-12-14T23:53:00.000Z"));
});

test("the founder's upcoming rituals come from the jobs queue like every tenant's (PR 5 task 3)", async () => {
  // The JSON-based founder display is removed: the founder tenant reads
  // the queue with its own tenant_id, exactly like a tenant.
  const kinds = [];
  const db = async (strings, ...values) => {
    const text = strings.join("?");
    assert.match(text, /jobs\.status IN \('pending', 'running'\)/);
    kinds.push(values[0]);
    return [{ project: "demo-site", status: "pending", run_at: new Date("2026-12-14T23:53:00Z"), pending_sprint: null, in_flight_sprint: null }];
  };
  const rows = await up.loadUpcomingRituals(db, { tenant_id: "f", founder: true }, NOW);
  assert.deepEqual(plain(kinds.sort()), ["scrum", "weekly_planning"]);
  assert.equal(rows.length, 2);
  assert.ok(rows.every((r) => r.project === "demo-site"));
});

test("the upcoming list renders kind, project and time; an empty one says why", () => {
  const html = renderToStaticMarkup(
    React.createElement(view.UpcomingRituals, {
      rituals: [
        { kind: "scrum", label: "Scrum", project: "demo-site", runAt: "2026-12-14T23:53:00.000Z", when: "4:53 PM MST (in 11h 53m)", state: "scheduled" },
        { kind: "weekly_planning", label: "Sprint planning", project: null, runAt: null, when: "waiting on your approval of Sprint 7", state: "waiting" },
      ],
    }),
  );
  assert.match(html, /Upcoming/);
  assert.match(html, /Scrum.*demo-site.*4:53 PM MST \(in 11h 53m\)/s);
  assert.match(html, /all projects/);
  assert.match(html, /data-ritual-state="waiting"/);
  const empty = renderToStaticMarkup(React.createElement(view.UpcomingRituals, { rituals: [] }));
  assert.match(empty, /No rituals scheduled yet/);
});

test("a meeting card carries the date and time the ritual ran", () => {
  assert.equal(up.formatRanAt("2026-12-09T14:02:00.000Z"), "Dec 9, 7:02 AM MST");
  const list = load("components/meetings/MeetingsList.tsx", {
    "next/link": { __esModule: true, default: (p) => React.createElement("a", { href: p.href, className: p.className }, p.children) },
    "@/lib/meetings/format": load("lib/meetings/format.ts"),
    "@/components/time/LocalTime": load("components/time/LocalTime.tsx", {
      "@/lib/time-format": load("lib/time-format.ts"),
    }),
    "./RoundTable": { RoundTable: () => null },
  });
  const meeting = (over) => ({
    run_id: "r1", crew: "planning", ritual_label: "Sprint planning", ritual_agenda: "Plan the sprint",
    multi_agent: true, project: "demo-site", decision_id: null,
    started_at: "2026-12-09T14:02:00.000Z", last_event_at: "2026-12-09T14:20:00.000Z",
    status: "completed", seats: [], latest_turn: null, total_turns: 4, ...over,
  });
  const html = renderToStaticMarkup(
    React.createElement(list.MeetingsList, {
      meetings: [meeting({}), meeting({ run_id: "r2", status: "in_progress", started_at: "2026-12-14T11:50:00.000Z" })],
    }),
  );
  assert.match(html, /Ran <time dateTime="2026-12-09T14:02:00.000Z">/);
  assert.match(html, /Started <time dateTime="2026-12-14T11:50:00.000Z">/);
  assert.match(html, /<time dateTime="2026-12-09T14:02:00.000Z"/i);
});

test("the Meetings page puts Upcoming above the meeting history", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "app/hq/meetings/page.tsx"), "utf8");
  assert.ok(src.indexOf("<UpcomingRituals") < src.indexOf("<MeetingsList"));
  assert.match(src, /loadUpcomingRituals\(sql\(\), tenant\)/);
});
