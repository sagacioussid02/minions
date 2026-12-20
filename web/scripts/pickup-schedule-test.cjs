process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issues #197 and #201: HQ pickup times must match what actually runs, for
// the viewer who is looking, and a failed dispatch must stay visible.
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
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": json(
    "../../src/minions/scheduled/ritual_schedules.json",
  ),
  "../../src/minions/scheduled/workflow_schedules.json": json(
    "../../src/minions/scheduled/workflow_schedules.json",
  ),
});
const { pickupNotice } = load("lib/pickup-notice.ts", { "./cron-schedule": cron, "./time-format": load("lib/time-format.ts") });

// Saturday Dec 5 2026, 22:51 UTC: the time of the first-user check.
const NOW = new Date("2026-12-05T22:51:00Z");

test("founder pickups follow the Mon/Wed/Fri execute workflows", () => {
  const { text } = pickupNotice({ expedited: false, engineer_dispatch: null }, true, NOW);
  assert.match(text, /^Next engineer pickup: Mon 5:15 AM MST/);
  assert.match(text, /expedited lane: Mon 4:00 AM MST/);
});

test("tenants are never shown the founder's sweeps", () => {
  const { text, title } = pickupNotice({ expedited: true, engineer_dispatch: null }, false, NOW);
  assert.equal(text, "Engineer pickup: next runner check 3:55 PM MST (in 4m)");
  assert.doesNotMatch(text + title, /12:15|11:00|1,3,5/);
});

test("a job that could not be queued stays on the card with the safety net", () => {
  const notice = pickupNotice(
    { expedited: false, engineer_dispatch: { status: "failed", at: "2026-12-05T21:57:10Z" } },
    false,
    NOW,
  );
  assert.equal(notice.tone, "danger");
  assert.match(notice.text, /could not be queued when you approved \(2:57 PM MST\)/);
  assert.match(notice.text, /hourly safety-net sweep/);
});

test("a queued job says when it was queued and when the runner next checks", () => {
  const notice = pickupNotice(
    { expedited: false, engineer_dispatch: { status: "dispatched", at: "2026-12-05T22:40:00Z" } },
    false,
    NOW,
  );
  assert.equal(notice.tone, "muted");
  assert.equal(notice.text, "Engineer run queued 3:40 PM MST · next runner check: 3:55 PM MST (in 4m)");
});

test("rituals that only run for the founder are not counted down for tenants", () => {
  assert.equal(cron.describeScheduleFor(cron.CRON_SCHEDULES.scrum, false, NOW), "not scheduled for this workspace");
  assert.equal(cron.describeScheduleFor(cron.CRON_SCHEDULES.scrum, true, NOW), "Wed 7:00 AM MST (in 3d 15h)");
});

test("a workflow with several crons reports the soonest one", () => {
  // crew_heartbeat: Mon 13:30 and Wed 17:00.
  const tuesday = new Date("2026-12-08T12:00:00Z");
  assert.match(cron.describeScheduleFor(cron.CRON_SCHEDULES["crew-heartbeat"], true, tuesday), /^Wed 10:00 AM MST/);
});

// ---- #227: the card shows the execute job's real state --------------------------

function withJob(job) {
  return { expedited: false, engineer_dispatch: { status: "dispatched", at: "2026-12-05T22:40:00Z" }, execution_job: { attempts: 0, last_error: null, ...job } };
}

test("a queued job says it is waiting for the runner, and when it next checks", () => {
  const n = pickupNotice(withJob({ status: "pending", run_at: "2026-12-05T22:44:00Z" }), false, NOW);
  assert.equal(n.text, "Engineer run queued since 3:44 PM MST · waiting for the job runner (next check: 3:55 PM MST (in 4m))");
});

test("a running job reads as in progress", () => {
  assert.equal(pickupNotice(withJob({ status: "running", run_at: "2026-12-05T22:44:00Z" }), false, NOW).text, "Engineer run in progress");
});

test("a retrying job shows its error and retry time", () => {
  const n = pickupNotice(withJob({ status: "pending", run_at: "2026-12-05T23:20:00Z", attempts: 1, last_error: "LLM 529" }), false, NOW);
  assert.equal(n.tone, "warn");
  assert.equal(n.text, "Engineer run retrying at 4:20 PM MST after: LLM 529");
});

test("a dead job is a danger notice with its error", () => {
  const n = pickupNotice(withJob({ status: "dead", run_at: "2026-12-05T22:44:00Z", attempts: 3, last_error: "boom" }), false, NOW);
  assert.equal(n.tone, "danger");
  assert.equal(n.text, "Engineer run failed after 3 tries: boom");
});

