process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Coming up (openspec coming-up, task 1): sources, the enforcer rule, overdue,
// collapsed checks, ordering, the horizon, and the tenant-scoped read.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, console, Promise, Map, Set, JSON, Number, Math, Array, Object, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const cron = load("lib/cron-schedule.ts", { "./time-format": load("lib/time-format.ts") });
const up = load("lib/upcoming.ts", {
  "./cron-schedule": cron, "./time-format": load("lib/time-format.ts"),
  "./job-queries": load("lib/job-queries.ts", { "./cron-schedule": cron, "./error-presentation": {} }),
});

const NOW = new Date("2026-12-16T12:00:00Z"); // a Wednesday
const H = 3600000;
const at = (h) => new Date(NOW.getTime() + h * H).toISOString();
const empty = { founder: false, jobs: [], questions: [], decisions: [], consents: [] };
const build = (over, days = 7) => up.buildUpcoming({ ...empty, ...over }, NOW, days);
const kinds = (r) => Array.from(r.items.map((i) => i.kind));

test("a tenant's queued planning and standup are crew rituals with what follows", () => {
  const r = build({
    jobs: [
      { kind: "scrum", project: "demo", run_at: at(5), status: "pending" },
      { kind: "weekly_planning", project: "demo", run_at: at(30), status: "pending" },
    ],
  });
  assert.deepEqual(Array.from(r.items.map((i) => i.title)), ["Standup", "Sprint planning"]);
  assert.equal(r.items[1].next, "A sprint proposal for you to approve");
  assert.equal(r.items[0].who, "crew");
  assert.equal(r.items[0].source, "the job queue");
});

test("recurring checks collapse to one row per kind and project, at the soonest run", () => {
  const r = build({
    jobs: [
      { kind: "site_sentry", project: "demo", run_at: at(0.3), status: "pending" },
      { kind: "site_sentry", project: "demo", run_at: at(0.1), status: "pending" },
      { kind: "site_sentry", project: "other", run_at: at(0.2), status: "pending" },
      { kind: "pr_review", project: "demo", run_at: at(1), status: "pending" },
    ],
  });
  const checks = r.items.filter((i) => i.kind === "check");
  assert.equal(checks.length, 3);
  const demo = checks.find((c) => c.id === "check:site_sentry:demo");
  assert.equal(demo.at, at(0.1));
  assert.equal(demo.every, "every 10 minutes when monitoring; discovery every 6 hours otherwise");
});

test("a pending job well past its time is overdue and says how late", () => {
  const r = build({
    jobs: [
      { kind: "scrum", project: "demo", run_at: at(-3), status: "pending" },
      { kind: "scrum", project: "fine", run_at: at(-0.1), status: "pending" }, // inside the grace
    ],
  });
  const overdue = r.items.filter((i) => i.kind === "overdue");
  assert.equal(overdue.length, 1);
  assert.equal(overdue[0].title, "Standup was due 3h ago and hasn't run");
  assert.equal(r.items.filter((i) => i.kind === "ritual").length, 1);
});

test("a running job is shown as running, never as overdue", () => {
  const r = build({ jobs: [{ kind: "scrum", project: "demo", run_at: at(-3), status: "running" }] });
  assert.equal(r.items[0].kind, "ritual");
  assert.match(r.items[0].title, /running now/);
});

const q = (over = {}) => ({
  id: "q1", project: "demo", question: "Which auth provider?", status: "asked", risk: "low",
  asked_at: at(-2), decide_at: at(46), nudges_sent: 0, ...over,
});

test("a question the sweep asked has a real deadline and a reminder", () => {
  const r = build({ questions: [q()] });
  const titles = Array.from(r.items.map((i) => i.title));
  assert.ok(titles.includes("The crew decides without you: Which auth provider?"));
  assert.ok(titles.includes("Reminder about: Which auth provider?"));
  assert.ok(r.items.every((i) => i.who === "owner"));
  assert.equal(r.items.find((i) => i.id === "nudge:q1:0").at, at(22)); // asked 2h ago + 24h
});

test("question deadlines and reminders point to the actual owner inbox", () => {
  for (const founder of [false, true]) {
    const r = build({ founder, questions: [q()] });
    const href = founder ? "/admin#questions" : "/hq/decisions#questions";
    assert.equal(r.items.find((i) => i.id === "question:q1").href, href);
    assert.equal(r.items.find((i) => i.id === "nudge:q1:0").href, href);
  }
});

test("the site check description distinguishes monitoring and discovery", () => {
  const r = build({ jobs: [{ kind: "site_sentry", project: "demo", run_at: at(5), status: "pending" }] });
  const check = r.items[0];
  assert.equal(check.at, at(5));
  assert.equal(check.href, "/hq/sentry");
  assert.equal(check.every, "every 10 minutes when monitoring; discovery every 6 hours otherwise");
  const scheduler = fs.readFileSync(path.join(__dirname, "../../src/minions/scheduled/scheduler.py"), "utf8");
  assert.match(scheduler, /SENTRY_PROBE_INTERVAL = timedelta\(minutes=10\)/);
  assert.match(scheduler, /SENTRY_DISCOVER_INTERVAL = timedelta\(hours=6\)/);
});

test("a high-risk question closes instead of being decided", () => {
  const r = build({ questions: [q({ risk: "high" })] });
  assert.match(r.items.find((i) => i.id === "question:q1").title, /^Closes if you don't answer/);
});

test("a question nobody has asked yet, or a closed one, has no clock", () => {
  assert.equal(build({ questions: [q({ asked_at: null })] }).items.length, 0);
  assert.equal(build({ questions: [q({ status: "answered" })] }).items.length, 0);
  // all reminders sent: only the deadline remains
  assert.equal(build({ questions: [q({ nudges_sent: 2 })] }).items.length, 1);
});

const d = (over = {}) => ({
  id: "d1", project: "demo", summary: "Add search", created_at: at(-10), proceed_after: null, sprint_number: 4, ...over,
});

test("a tenant's pending proposal waits with no deadline, because nothing enforces one", () => {
  const r = build({ decisions: [d(), d({ id: "d2", proceed_after: at(20) })] });
  assert.deepEqual(kinds(r), ["waiting", "waiting"]);
  assert.equal(r.items[0].at, null);
  assert.match(r.items[0].title, /Waiting on you: Sprint 4 proposal/);
  assert.match(r.items[0].source, /proposed 10h ago/);
});

test("the founder's proposals carry the daily check's real deadline", () => {
  const r = build({ founder: true, decisions: [d(), d({ id: "d2", sprint_number: null, proceed_after: at(20) })] });
  const timeout = r.items.find((i) => i.id === "timeout:d1");
  const proceed = r.items.find((i) => i.id === "proceed:d2");
  assert.equal(timeout.kind, "deadline");
  assert.match(timeout.source, /72 h after it was proposed, at the next daily check/);
  // the deadline is the first daily check after created + 72h, never before it
  assert.ok(Date.parse(timeout.at) >= Date.parse(at(-10 + 72)));
  assert.match(proceed.title, /^Goes ahead unless you say no: Add search/);
  assert.ok(Date.parse(proceed.at) >= Date.parse(at(20)));
});

test("the founder sees the org cron schedule; a tenant does not", () => {
  const f = build({ founder: true }, 14);
  const ids = Array.from(f.items.map((i) => i.id));
  assert.ok(ids.includes("cron:scrum"));
  assert.ok(ids.includes("cron:weekly"));
  assert.ok(f.items.every((i) => i.project === null));
  assert.equal(f.items.find((i) => i.id === "cron:scrum").at, "2026-12-16T14:00:00.000Z");
  assert.equal(build({}).items.length, 0);
});

test("autonomy consent ending is the owner's deadline, only while consent is active", () => {
  const r = build({
    consents: [
      { project: "demo", expires_at: at(48), active: true },
      { project: "paused", expires_at: at(48), active: false },
      { project: "gone", expires_at: at(-1), active: true },
    ],
  });
  assert.equal(r.items.length, 1);
  assert.equal(r.items[0].title, "Your autonomy consent ends");
});

test("owner deadlines first, then overdue, then the crew, then what waits without a time", () => {
  const r = build({
    jobs: [
      { kind: "scrum", project: "demo", run_at: at(1), status: "pending" },
      { kind: "scrum", project: "late", run_at: at(-2), status: "pending" },
    ],
    questions: [q({ nudges_sent: 2, decide_at: at(40) })],
    decisions: [d()],
  });
  assert.deepEqual(kinds(r), ["deadline", "overdue", "ritual", "waiting"]);
});

test("items past the horizon are counted, not dropped silently, and the card cap counts too", () => {
  const r = build({
    jobs: [
      { kind: "scrum", project: "a", run_at: at(2), status: "pending" },
      { kind: "weekly_planning", project: "a", run_at: at(24 * 10), status: "pending" },
    ],
  });
  assert.equal(r.items.length, 1);
  assert.equal(r.later, 1);
  assert.equal(build({ jobs: [{ kind: "weekly_planning", project: "a", run_at: at(24 * 10), status: "pending" }] }, 14).later, 0);
  const many = build({
    jobs: Array.from({ length: 12 }, (_, i) => ({ kind: "scrum", project: `p${i}`, run_at: at(i + 1), status: "pending" })),
  });
  const capped = up.capItems(many, 8);
  assert.equal(capped.items.length, 8);
  assert.equal(capped.later, 4);
});

function fakeDb(results) {
  const calls = [];
  const db = (strings, ...values) => {
    calls.push({ text: strings.join("?"), values });
    return Promise.resolve(results.shift() ?? []);
  };
  return { db, calls };
}

test("every read is scoped to the tenant", async () => {
  const { db, calls } = fakeDb([[], [], [], [], [], []]);
  const r = await up.loadUpcoming(db, { tenant_id: "t1", founder: false }, NOW);
  assert.equal(r.items.length, 0);
  assert.equal(calls.length, 7);
  for (const c of calls) {
    assert.match(c.text, /tenant_id = \?/);
    assert.ok(c.values.includes("t1"));
  }
});

test("rows are read into the shape the builder expects", async () => {
  const { db } = fakeDb([
    [{ kind: "scrum", project: "demo", run_at: new Date(at(3)), status: "pending" }],
    [{ id: "q1", project: "demo", status: "asked", payload: { question: "Which?", risk: "low", asked_at: at(-1), decide_at: at(40), nudges_sent: 2 } }],
    [{ id: "d1", project: "demo", created_at: new Date(at(-5)), sprint_number: 2, payload: { summary: "x" } }],
    [{ name: "demo", consented: at(-24), expires: at(24 * 5), paused: null }],
    [],
    [{ open: 2, never_checked: 0, oldest: new Date(at(-1)) }],
  ]);
  const r = await up.loadUpcoming(db, { tenant_id: "t1", founder: false }, NOW);
  assert.deepEqual(kinds(r), ["deadline", "deadline", "ritual", "waiting"]);
});

test("a failed read is null, never an empty schedule", async () => {
  const log = console.error;
  console.error = () => {};
  try {
    assert.equal(await up.loadUpcoming(() => Promise.reject(new Error("down")), { tenant_id: "t1", founder: false }, NOW), null);
  } finally {
    console.error = log;
  }
});

test("a late recurring check is overdue, not hidden inside its next run", () => {
  const r = build({
    jobs: [
      { kind: "site_sentry", project: "demo", run_at: at(-2), status: "pending" },
      { kind: "site_sentry", project: "demo", run_at: at(0.2), status: "pending" },
    ],
  });
  const overdue = r.items.filter((i) => i.kind === "overdue");
  assert.equal(overdue.length, 1);
  assert.equal(overdue[0].title, "Site checks was due 2h ago and hasn't run");
  assert.equal(r.items.filter((i) => i.kind === "check").length, 1);
});

test("a ritual the heartbeat saw missed is overdue for the founder, with its own source", () => {
  const r = build({ founder: true, missed: [{ project: "demo", label: "Scrum", expected_at: at(-30) }] });
  const m = r.items.find((i) => i.id.startsWith("missed:"));
  assert.equal(m.kind, "overdue");
  assert.equal(m.title, "Scrum was due 30h ago and hasn't run");
  assert.match(m.source, /missed-ritual record/);
});

test("open PRs whose CI status is older than the sweep allows make the sweep overdue", () => {
  const stale = { open: 5, never_checked: 0, oldest_checked_at: at(-24 * 9) };
  const f = build({ founder: true, prSync: stale });
  const item = f.items.find((i) => i.id === "overdue:pr-sync");
  assert.equal(item.title, "PR status has not been refreshed for 9d");
  assert.match(item.source, /last CI check recorded on an open PR/);
  // twice-weekly founder sweeps: 3 days is normal; hourly tenant syncs: 7 hours is not
  const late = (r) => r.items.filter((i) => i.kind === "overdue").length;
  assert.equal(late(build({ founder: true, prSync: { open: 5, never_checked: 0, oldest_checked_at: at(-24 * 3) } })), 0);
  assert.equal(build({ prSync: { open: 2, never_checked: 0, oldest_checked_at: at(-3) } }).items.length, 0);
  assert.equal(build({ prSync: { open: 2, never_checked: 0, oldest_checked_at: at(-7) } }).items.length, 1);
});

test("no open PRs, or none checked yet, never invents a late sweep from nothing", () => {
  assert.equal(build({ founder: true, prSync: { open: 0, never_checked: 0, oldest_checked_at: null } }).items.filter((i) => i.kind === "overdue").length, 0);
  assert.equal(build({ prSync: null }).items.length, 0);
  const never = build({ prSync: { open: 2, never_checked: 2, oldest_checked_at: null } });
  assert.match(never.items[0].title, /2 open PRs have never had their CI status checked/);
});

test("the reminder and timeout numbers match the Python that enforces them", () => {
  const sweep = fs.readFileSync(path.join(__dirname, "../../src/minions/questions/sweep.py"), "utf8");
  const m = /nudges: tuple\[timedelta, \.\.\.\] = \(([^)]*)\)\s*,?\s*\n/.exec(sweep) || /nudges: tuple\[timedelta, \.\.\.\] = \((.*)\)/.exec(sweep);
  assert.ok(m, "the nudges default in sweep.py was not found");
  const hours = Array.from(m[1].matchAll(/hours=(\d+)/g), (x) => Number(x[1]));
  assert.deepEqual(Array.from(up.QUESTION_NUDGES_HOURS), hours);
  const service = fs.readFileSync(path.join(__dirname, "../../src/minions/approval/service.py"), "utf8");
  assert.equal(Number(/DEFAULT_TIMEOUT_HOURS\s*(?::\s*\w+)?\s*=\s*(\d+)/.exec(service)[1]), up.PROPOSAL_TIMEOUT_HOURS);
});

test("Coming up suppresses a stale first planning slot while Crew reports initial analysis", () => {
  const jobs = [{ kind: "weekly_planning", project: "demo", run_at: at(5), status: "pending" }];
  assert.ok(!kinds(build({ jobs, planning: [{ project: "demo", state: "analysis" }] })).includes("ritual"));
  assert.ok(kinds(build({ jobs, planning: [{ project: "demo", state: "scheduled", runAt: at(5) }] })).includes("ritual"));
});
