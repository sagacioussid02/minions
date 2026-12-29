process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// One timestamp format for all of HQ (Sidd, Dec 18): every surface renders
// instants through lib/time-format (or the <LocalTime> component built on
// it) — viewer's local zone, abbreviation shown, never hardcoded UTC and
// never an unlabeled runtime-local toLocaleString that paints the server's
// zone on SSR and the browser's after hydration (the "16:48" → "23:48"
// reload flip).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    Intl,
    console,
    process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const tf = load("lib/time-format.ts");

// The instant the watch caught flipping: 23:48 UTC = 4:48 PM in Denver.
const INSTANT = "2026-12-18T23:48:00.000Z";

test("datetime renders in the local zone with its abbreviation", () => {
  assert.equal(tf.formatLocalDateTime(INSTANT), "Dec 18, 4:48 PM MST");
  assert.equal(tf.formatLocalDateTime(new Date(INSTANT)), "Dec 18, 4:48 PM MST");
  assert.equal(tf.formatLocalDateTime(Date.parse(INSTANT)), "Dec 18, 4:48 PM MST");
});

test("time-only and date-only variants share the one formatter", () => {
  assert.equal(tf.formatLocalTime(INSTANT), "4:48 PM MST");
  assert.equal(tf.formatLocalTime("2026-12-18T23:48:09.000Z", { seconds: true }), "4:48:09 PM MST");
  assert.equal(tf.formatLocalDateTime(INSTANT, { seconds: true, year: true }), "Dec 18, 2026, 4:48:00 PM MST");
  assert.equal(tf.formatLocalDate(INSTANT), "Dec 18");
  assert.equal(tf.formatLocalDate(INSTANT, { weekday: true }), "Fri, Dec 18");
});

test("the zone follows the runtime, not a hardcoded value", () => {
  process.env.TZ = "America/New_York";
  try {
    assert.equal(tf.formatLocalDateTime(INSTANT), "Dec 18, 6:48 PM EST");
  } finally {
    process.env.TZ = "America/Denver";
  }
  assert.equal(tf.formatLocalDateTime(INSTANT), "Dec 18, 4:48 PM MST");
});

test("invalid instants render as empty, never as a bogus date", () => {
  assert.equal(tf.formatLocalDateTime(null), "");
  assert.equal(tf.formatLocalDateTime(undefined), "");
  assert.equal(tf.formatLocalDateTime(""), "");
  assert.equal(tf.formatLocalTime("not a date"), "");
  assert.equal(tf.formatLocalDate(NaN), "");
});

test("the converted helpers render through the shared formatter", () => {
  const cron = load("lib/cron-schedule.ts", {
    "./time-format": tf,
    "../../src/minions/scheduled/ritual_schedules.json": { __esModule: true, default: require("../../src/minions/scheduled/ritual_schedules.json") },
    "../../src/minions/scheduled/workflow_schedules.json": { __esModule: true, default: require("../../src/minions/scheduled/workflow_schedules.json") },
  });
  assert.equal(
    cron.describeTime(new Date("2026-12-19T14:00:00.000Z"), new Date("2026-12-18T14:00:00.000Z")),
    "Sat 7:00 AM MST (in 1d)",
  );
  const up = load("lib/upcoming-rituals.ts", {
    "./cron-schedule": cron,
    "./job-queries": { describeRitualState: () => "", tenantRitualStates: async () => [] },
    "./time-format": tf,
  });
  assert.equal(up.formatRanAt("2026-12-09T14:02:00.000Z"), "Dec 9, 7:02 AM MST");
  const ident = load("lib/sprint-identity.ts", { "./time-format": tf });
  assert.equal(
    ident.proposalIdentity({ sprint_number: 2, proposed_at: "2026-12-04T21:50:32.483Z" }),
    "Sprint 2 · proposed Dec 4, 2:50 PM MST",
  );
});

test("source pins: no surface formats timestamps ad hoc anymore", () => {
  const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
  // Lib helpers that used to hardcode UTC now import the shared formatter.
  for (const f of [
    "lib/cron-schedule.ts",
    "lib/incidents.ts",
    "lib/incident-brief.ts",
    "lib/pickup-notice.ts",
    "lib/sprint-identity.ts",
    "lib/upcoming.ts",
    "lib/upcoming-rituals.ts",
    "lib/needs-you.ts",
    "lib/sprint-status.ts",
  ]) {
    assert.match(read(f), /from "\.\/time-format"/, f);
  }
  // No ad-hoc locale formatting left in the converted lib helpers.
  for (const f of ["lib/needs-you.ts", "lib/sprint-status.ts"]) {
    assert.doesNotMatch(read(f), /toLocale(Date|Time)?String/, f);
  }
  // Standalone stamps in components go through <LocalTime> (mounted gate),
  // and the two question surfaces use the shared date formatter.
  for (const f of [
    "components/sidebar/Sidebar.tsx",
    "components/meetings/MeetingsList.tsx",
    "components/meetings/LiveMeeting.tsx",
    "components/bench/CompanyBenchMeetings.tsx",
    "components/roster/RosterDetail.tsx",
    "components/agents/WorkList.tsx",
    "components/river/River.tsx",
    "components/replay/TimeScrubber.tsx",
    "components/war-room/ParkingLot.tsx",
    "app/hq/decisions/[id]/page.tsx",
  ]) {
    assert.match(read(f), /components\/time\/LocalTime/, f);
  }
  for (const f of ["components/crew/QuestionsInbox.tsx", "components/hq/QuestionOverlay.tsx"]) {
    assert.match(read(f), /formatLocalDate/, f);
    assert.doesNotMatch(read(f), /toLocaleDateString/, f);
  }
  // The old unlabeled or UTC-hardcoded component calls are gone.
  for (const f of [
    "components/sidebar/Sidebar.tsx",
    "components/meetings/LiveMeeting.tsx",
    "components/bench/CompanyBenchMeetings.tsx",
    "components/roster/RosterDetail.tsx",
    "components/agents/WorkList.tsx",
  ]) {
    assert.doesNotMatch(read(f), /toLocale(Date|Time)?String/, f);
  }
});
