process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}, extra = "") {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8") + extra;
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    Date,
    console,
    process: { env: {} },
    require: (name) => name in imports ? imports[name] : require(name),
  });
  return exports;
}

const schedules = require("../../src/minions/scheduled/ritual_schedules.json");
const workflowSchedules = require("../../src/minions/scheduled/workflow_schedules.json");
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": {
    __esModule: true,
    default: schedules,
  },
  "../../src/minions/scheduled/workflow_schedules.json": {
    __esModule: true,
    default: workflowSchedules,
  },
});
const roles = load("lib/roles.ts");
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": ep });
const grouping = load("lib/stage-grouping.ts");
const evidence = load("lib/evidence.ts", { "./sentry": load("lib/sentry.ts") });
const timestamp = new Date("2026-12-09T17:00:00Z");
const event = {
  id: 1,
  ts: timestamp.toISOString(),
  event: "ritual_missed",
  project: "demo-site",
  role: null,
  decision_id: null,
  decision_summary: null,
  crew: "cadence_watch",
  run_id: "ritual-missed-scrum-1",
  error: null,
  payload: {
    label: "Scrum",
    ritual: "scrum",
    expected_at: "2026-12-09T14:00:00+00:00",
  },
};

test("HQ ritual countdowns use the real weekly workflow days", () => {
  const saturday = new Date("2026-12-05T15:00:00Z");
  assert.equal(cron.CRON_SCHEDULES.scrum.expr, "0 14 * * 3");
  assert.equal(
    cron.nextCronTick(cron.CRON_SCHEDULES.scrum.expr, saturday).toISOString(),
    "2026-12-09T14:00:00.000Z",
  );
  assert.equal(
    cron.nextCronTick(cron.CRON_SCHEDULES.weekly.expr, saturday).toISOString(),
    "2026-12-07T09:00:00.000Z",
  );
});

test("HQ activity feed renders a missed ritual as a highlighted incident", () => {
  assert.match(renderer.describe(event), /Scrum MISSED RUN/);
  assert.match(renderer.describe(event), /2026-12-09T14:00:00\+00:00/);
  const river = load("components/river/River.tsx", {
    "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
    "@tanstack/react-query": { useQuery: () => ({ data: { events: [] } }) },
    "@/lib/activity-renderer": renderer,
    "@/lib/roles": roles,
    "@/lib/stage-grouping": grouping,
    "@/lib/evidence": evidence,
  }, "\nexports.testActivityRow = ActivityRow;");
  const html = renderToStaticMarkup(React.createElement(river.testActivityRow, { event }));
  assert.match(html, /MISSED RUN/);
  assert.match(html, /border-l-2 border-rose-500/);
});
