/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 1: the lively Home derivations. The digest, presence strip and
// instructions card are pure functions of the existing queries' output —
// these tests pin the counting rules (what counts as new, what counts as
// verified) and the feature-parity guard (the redesign drops nothing).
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
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const sentry = load("lib/sentry.ts");
const schemas = load("lib/schemas.ts");
const decisionsInbox = load("lib/decisions-inbox.ts", { "./schemas": schemas });
const failureEvents = load("lib/failure-events.ts");
const lively = load("lib/lively-home.ts", {
  "./failure-events": failureEvents,
  "./sentry": sentry,
  "./schemas": schemas,
  "./decisions-inbox": decisionsInbox,
});

const NOW = new Date("2026-12-14T18:00:00.000Z");
const ev = (id, event, hoursAgo) => ({
  id,
  ts: new Date(NOW.getTime() - hoursAgo * 3600_000).toISOString(),
  event,
  project: "hello-minions",
  role: null,
  decision_id: null,
  decision_summary: null,
  crew: null,
  run_id: null,
  error: null,
  payload: null,
});
const needsYou = {
  pending: [],
  pendingTotal: 2,
  latestFailure: null,
  nextRun: null,
  platform: [],
  questions: { total: 3, nextDecide: null, highRisk: 0, nextDrop: null },
};
const cost = {
  today_usd: 0.1,
  week_to_date_usd: 1.5,
  lifetime_usd: 2.71,
  week_cap_usd: 25,
  fraction_of_week_cap: 0.06,
  sandbox_limits: [],
  ledger: { status: "recorded", effective_rows: 9, raw_rows: 9, run_count: 3, work_evidence: 0, paid_evidence: 0, source_at: "2026-12-29T20:00:00Z" },
};
const health = {
  projects: [
    {
      project: "a",
      ok: false,
      checks: [
        { state: "verified", ok: true, last_check_at: "2026-12-14T17:58:00.000Z", last_ok_at: "2026-12-14T17:58:00.000Z", samples_24h: 10 },
        { state: "unverified", ok: false },
      ],
    },
    {
      project: "b",
      ok: false,
      checks: [
        { state: "verified", ok: true, last_check_at: "2026-12-14T17:58:00.000Z", last_ok_at: "2026-12-14T17:58:00.000Z", samples_24h: 10 },
        { state: "failing", ok: false },
      ],
    },
  ],
  renewals: [],
};

test("digest counts only what happened after the watermark", () => {
  const since = new Date(NOW.getTime() - 5 * 3600_000).toISOString();
  const events = [
    ev(9, "audit_finding_created", 2),
    ev(8, "crew_failed", 3),
    ev(6, "audit_finding_created", 9), // before the watermark
    ev(5, "site_down", 10), // before the watermark
  ];
  // Merges come from engineer_runs timestamps, not from feed events.
  const hoursAgo = (h) => new Date(NOW.getTime() - h * 3600_000).toISOString();
  const d = lively.digestSince(events, needsYou, [hoursAgo(1), hoursAgo(4), hoursAgo(9)], cost, health, since, NOW);
  assert.equal(d.prsMerged, 2);
  assert.equal(d.findings, 1);
  assert.equal(d.failures, 1);
  assert.equal(d.watermarkEventId, 6, "first event not counted as new");
});

test("digest without a watermark falls back to the last 24 hours", () => {
  const events = [ev(3, "audit_finding_created", 2), ev(2, "audit_finding_created", 30), ev(1, "crew_failed", 49)];
  const hoursAgo = (h) => new Date(NOW.getTime() - h * 3600_000).toISOString();
  const d = lively.digestSince(events, needsYou, [hoursAgo(2), hoursAgo(30)], cost, health, null, NOW);
  assert.equal(d.prsMerged, 1);
  assert.equal(d.failures, 0);
  assert.equal(d.watermarkEventId, 2);
});

test("needs-you count is approvals + questions from loadNeedsYou, nothing else", () => {
  const d = lively.digestSince([], needsYou, [], cost, health, null, NOW);
  assert.equal(d.needsYou, 5);
});

test("health headline is the #309 checkCounts summed over projects", () => {
  const d = lively.digestSince([], needsYou, [], cost, health, null, NOW);
  // Field-wise: the digest object is built inside the vm realm.
  assert.equal(d.health.verified, 2);
  assert.equal(d.health.failing, 1);
  assert.equal(d.health.unverified, 1);
  assert.equal(d.health.total, 4);
});

test("spend comes straight from costSummary", () => {
  const d = lively.digestSince([], needsYou, [], cost, health, null, NOW);
  assert.equal(d.spend.weekUsd, 1.5);
  assert.equal(d.spend.capUsd, 25);
  assert.ok(Math.abs(d.spend.fraction - 0.06) < 1e-9);
});

const agent = (over) => ({
  id: "engineer@p#1",
  display_name: "Ivy",
  role: "engineer",
  project: "p",
  last_event_at: "2026-12-14T17:00:00.000Z",
  last_event: "crew_checkin",
  detail: null,
  live_run: null,
  errored: false,
  ...over,
});

test("presence strip: busiest first", () => {
  const entries = lively.presenceStrip([
    agent({ id: "a-idle", display_name: "Idle", status: "available" }),
    agent({
      id: "a-run",
      display_name: "Runner",
      status: "running",
      live_run: { started_at: "2026-12-14T17:30:00.000Z", decision_summary: "Fix CI" },
    }),
    agent({ id: "a-blocked", display_name: "Blocked", status: "blocked", detail: "waiting on a secret" }),
  ]);
  assert.deepEqual(entries.map((e) => e.agentId), ["a-run", "a-blocked", "a-idle"]);
  assert.equal(entries[0].run.startedAt, "2026-12-14T17:30:00.000Z");
});

const lineFor = (over) =>
  lively.presenceLine(lively.presenceStrip([agent({ status: "available", ...over })])[0], NOW.getTime());

test("presence chips say what an agent is doing in plain words", () => {
  const run = { started_at: "2026-12-14T17:30:00.000Z", crew: "weekly_planning", decision_summary: "Write the CI workflow" };
  assert.equal(lineFor({ status: "running", live_run: run }), "Working on: Write the CI workflow");
  assert.equal(lineFor({ status: "running", live_run: { ...run, decision_summary: null } }), "In a weekly planning session");
  assert.equal(lineFor({ status: "blocked", detail: "waiting on product_owner" }), "Waiting on the product owner");
  assert.equal(lineFor({ status: "reviewing", detail: "PR #12" }), "Reviewing PR #12");
  assert.equal(lineFor({ last_event: "scrum_created", last_event_at: "2026-12-14T17:31:00.000Z" }), "Posted the scrum notes 29m ago");
  assert.equal(lineFor({ last_event: "some_new_event" }), "Last active 1h ago");
  assert.equal(lineFor({ last_event: null, last_event_at: null }), "No activity yet");
});

test("only a live run record makes an agent look busy", () => {
  assert.doesNotMatch(lineFor({ last_event: "crew_started", in_flight: true }), /Working/);
});

test("presence overlay: the live patch wins over the polled rows (#797 r3)", () => {
  const run = {
    run_id: "r1",
    crew: "engineer",
    project: "p",
    decision_id: null,
    decision_summary: "Implement feature",
    started_at: "2026-12-14T17:30:00.000Z",
  };
  const polled = [
    agent({ id: "eng@p", status: "available", in_flight: false, live_run: null, recent_events: [] }),
    agent({ id: "done@p", status: "running", in_flight: true, live_run: run, recent_events: [] }),
    agent({ id: "busy@p", status: "running", in_flight: true, live_run: run, recent_events: [] }),
  ];
  const patches = new Map([
    // First assignment arrives by SSE before the next poll: the
    // overlaid row is assigned/in-flight, so counts and splits derived
    // from it (Roster, Floor, strip) agree with the strip's dot.
    ["eng@p", { status: "assigned", detail: "Task waiting", in_flight: true }],
    // Completion arrives by SSE: not in flight, resting status — the
    // polled live_run is stale and must be cleared, or the card says
    // "available · working on: Implement feature".
    ["done@p", { status: "available", detail: null, in_flight: false }],
    // A still-running patch keeps its live_run record.
    ["busy@p", { status: "running", detail: null, in_flight: true }],
  ]);
  const live = lively.applyPresenceOverlay(polled, patches);
  assert.equal(live[0].status, "assigned");
  assert.equal(live[0].in_flight, true);
  assert.equal(lively.agentHasActivity(live[0]), true);
  assert.equal(live[1].status, "available");
  assert.equal(live[1].in_flight, false);
  assert.equal(live[1].live_run, null);
  assert.equal(live[2].live_run.decision_summary, "Implement feature");
  // No patches: the polled rows pass through untouched.
  assert.equal(lively.applyPresenceOverlay(polled, new Map()), polled);
});

test("presence overlay freshness fence: a stale patch never overwrites a newer polled row (#797 r4)", () => {
  const run = {
    run_id: "r1",
    crew: "engineer",
    project: "p",
    decision_id: null,
    decision_summary: "Implement feature",
    started_at: "2026-12-14T17:30:00.000Z",
  };
  const T0 = Date.parse("2026-12-14T17:31:00.000Z");
  // The poll has since seen the member running, live run attached.
  const polled = [
    agent({ id: "eng@p", status: "running", in_flight: true, live_run: run, recent_events: [] }),
  ];
  // Dot's r3 scenario: a lingering "available" patch from before the
  // run — held across an SSE reconnect — is OLDER than the poll that
  // saw the run. The polled row stands, run record included, so the
  // bench never counts the working member free or offers the loan.
  const stale = new Map([
    ["eng@p", { status: "available", detail: null, in_flight: false, observedAt: T0 }],
  ]);
  const fenced = lively.applyPresenceOverlay(polled, stale, T0 + 60_000);
  assert.equal(fenced[0].status, "running");
  assert.equal(fenced[0].in_flight, true);
  assert.equal(fenced[0].live_run.decision_summary, "Implement feature");
  // A patch received after the poll was fetched is fresher than the
  // snapshot and still wins — including the run-ended reconciliation.
  const fresh = new Map([
    ["eng@p", { status: "available", detail: null, in_flight: false, observedAt: T0 + 120_000 }],
  ]);
  const merged = lively.applyPresenceOverlay(polled, fresh, T0 + 60_000);
  assert.equal(merged[0].status, "available");
  assert.equal(merged[0].live_run, null);
  // A patch with no receipt stamp cannot be proven stale: it applies.
  const unstamped = new Map([
    ["eng@p", { status: "available", detail: null, in_flight: false }],
  ]);
  assert.equal(
    lively.applyPresenceOverlay(polled, unstamped, T0 + 60_000)[0].status,
    "available",
  );
  // Without a poll time the fence is off (older callers, replay).
  assert.equal(lively.applyPresenceOverlay(polled, stale)[0].status, "available");
  assert.equal(lively.applyPresenceOverlay(polled, stale)[0].live_run, null);
});

test("the strip starts with the crew that has recorded work; the never-active wait behind the toggle (#791)", () => {
  // One definition everywhere: a person is crew when any of their rows
  // has recorded work — an idle shared agent WITH a past event is crew
  // (the Roster counts that row active), not an "other". Only the
  // never-active wait behind the toggle.
  const rows = [
    agent({ id: "mine", display_name: "Mine", status: "available" }),
    agent({ id: "shared-idle", display_name: "Idle Shared", project: null, status: "available" }),
    agent({ id: "shared-busy", display_name: "Busy Shared", project: null, status: "running" }),
    agent({ id: "never", display_name: "Never", status: "available", last_event_at: null, last_event: null, recent_events: [] }),
  ];
  const { crew, others } = lively.splitCrewByRecordedWork(lively.presenceStrip(rows), rows);
  assert.deepEqual(crew.map((e) => e.agentId), ["shared-busy", "mine", "shared-idle"]);
  assert.deepEqual(others.map((e) => e.agentId), ["never"]);
  const counts = lively.crewCounts(rows);
  assert.equal(counts.total, 4);
  assert.equal(counts.acted, 3);
  assert.equal(counts.dormant, 1);
});

test("crew strip groups by person: one card per person across projects (#520)", () => {
  // The founder-tenant defect, verbatim shape: Vera the Engineer is
  // reviewing on one project and assigned on another — two seat
  // instances, one person, and the reviewing card must win.
  const entries = lively.groupPresenceByPerson(
    lively.presenceStrip([
      agent({
        id: "engineer@beta",
        display_name: "Vera",
        project: "beta",
        status: "assigned",
        detail: "blocker open 76h — lend engineer@AaaG to close it",
        last_event_at: "2026-12-14T16:00:00.000Z",
      }),
      agent({
        id: "engineer@AaaG",
        display_name: "Vera",
        project: "AaaG",
        status: "reviewing",
        detail: "PR #79",
        last_event_at: "2026-12-14T17:00:00.000Z",
      }),
      agent({ id: "manager@p", display_name: "Noor", role: "manager", status: "available" }),
    ]),
  );
  assert.equal(entries.length, 2);
  const vera = entries.find((e) => e.name === "Vera");
  assert.equal(vera.agentId, "engineer@AaaG");
  assert.equal(vera.status, "reviewing");
  assert.equal(vera.alsoCount, 1);
  assert.equal(lively.presenceLine(vera, NOW.getTime()), "Reviewing PR #79");
  assert.equal(entries.find((e) => e.name === "Noor").alsoCount, 0);
});

test("person grouping precedence: running beats assigned beats last-active (#520)", () => {
  const run = { started_at: "2026-12-14T17:30:00.000Z", crew: "execute", decision_summary: "Fix CI" };
  const grouped = lively.groupPresenceByPerson(
    lively.presenceStrip([
      // Assigned instance is the most recently active — status rank
      // still puts the live run first.
      agent({ id: "engineer@a", display_name: "Vera", project: "a", status: "assigned", detail: "do x", last_event_at: "2026-12-14T17:59:00.000Z" }),
      agent({ id: "engineer@b", display_name: "Vera", project: "b", status: "running", live_run: run, last_event_at: "2026-12-14T17:30:00.000Z" }),
      agent({ id: "engineer@c", display_name: "Vera", project: "c", status: "available", last_event_at: "2026-12-14T17:45:00.000Z" }),
    ]),
  );
  assert.equal(grouped.length, 1);
  assert.equal(grouped[0].agentId, "engineer@b");
  assert.equal(grouped[0].status, "running");
  assert.equal(grouped[0].alsoCount, 2);

  const assignedFirst = lively.groupPresenceByPerson(
    lively.presenceStrip([
      agent({ id: "engineer@a", display_name: "Vera", project: "a", status: "available", last_event_at: "2026-12-14T17:59:00.000Z" }),
      agent({ id: "engineer@b", display_name: "Vera", project: "b", status: "assigned", detail: "do x", last_event_at: "2026-12-14T17:00:00.000Z" }),
    ]),
  );
  assert.equal(assignedFirst[0].status, "assigned");
  assert.equal(assignedFirst[0].alsoCount, 1);
});

test("person grouping never merges distinct people (#520)", () => {
  const grouped = lively.groupPresenceByPerson(
    lively.presenceStrip([
      agent({ id: "engineer@a", display_name: "Vera", project: "a", status: "available" }),
      // Same name, different role: a different person.
      agent({ id: "qa_engineer@a", display_name: "Vera", role: "qa_engineer", project: "a", status: "available" }),
      // Same role, different name: a different person.
      agent({ id: "engineer@b", display_name: "Ivy", project: "b", status: "available" }),
      // Multi-seat holders carry suffixed names: distinct people.
      agent({ id: "engineer@c#2", display_name: "Sasha #2", project: "c", status: "available" }),
      agent({ id: "engineer@c", display_name: "Sasha", project: "c", status: "available" }),
      // No recorded name (name falls back to the agent id): unprovable
      // identity, never grouped.
      agent({ id: "engineer@d", display_name: null, project: "d", status: "available" }),
      agent({ id: "engineer@e", display_name: null, project: "e", status: "available" }),
    ]),
  );
  assert.equal(grouped.length, 7);
  assert.ok(grouped.every((e) => e.alsoCount === 0));
});

test("crew counts are directory counts after grouping (#520 + #791)", () => {
  const rows = [
    agent({ id: "engineer@a", display_name: "Vera", project: "a", status: "reviewing", detail: "PR #79" }),
    agent({ id: "engineer@b", display_name: "Vera", project: "b", status: "assigned", detail: "do x" }),
    agent({ id: "manager@a", display_name: "Noor", role: "manager", project: "a", status: "available" }),
    agent({ id: "legal@shared", display_name: "Lex", role: "legal", project: null, status: "available", last_event_at: null, last_event: null, recent_events: [] }),
  ];
  const entries = lively.groupPresenceByPerson(lively.presenceStrip(rows));
  const { crew, others } = lively.splitCrewByRecordedWork(entries, rows);
  // 4 directory rows, 3 people: 2 people in crew (Vera counted once)
  // + 1 never-active person behind the toggle.
  assert.equal(crew.length, 2);
  assert.equal(others.length, 1);
  // The numbers the strip's buttons print are crewCounts over the rows —
  // the same totals the Roster and the bench render (#791): Vera's two
  // acted rows count twice in the directory even though she is one chip,
  // and the dormant count is exactly the rows behind the toggle.
  const counts = lively.crewCounts(rows);
  assert.equal(counts.total, 4);
  assert.equal(counts.acted, 3);
  assert.equal(counts.dormant, 1);
  const membersBehindToggle = others.reduce((n, e) => n + 1 + e.alsoCount, 0);
  assert.equal(membersBehindToggle, counts.dormant);
});

test("roster split: never-active seats are dormant, anyone with a record is active (Phase 3)", () => {
  const ghost = agent({
    id: "legal@shared",
    role: "legal",
    project: null,
    status: "available",
    last_event_at: null,
    last_event: null,
    recent_events: [],
    in_flight: false,
  });
  const worker = agent({ id: "eng@p", status: "available", recent_events: [], in_flight: false });
  const assigned = agent({
    id: "qa@p",
    status: "assigned",
    last_event_at: null,
    last_event: null,
    recent_events: [],
    in_flight: false,
  });
  const broke = agent({
    id: "ops@p",
    status: "available",
    last_event_at: null,
    last_event: null,
    recent_events: [],
    in_flight: false,
    errored: true,
  });
  // #797 r6 (Dot r5 HOLD): the split is HISTORY — a status-only
  // "assigned" seat with no recorded event/output/decision is live
  // signal, not recorded work, so qa@p is dormant here even though
  // agentHasActivity (the live-or-history helper) still sees her.
  const { active, dormant } = lively.splitRoster([ghost, worker, assigned, broke]);
  assert.deepEqual(active.map((a) => a.id), ["eng@p", "ops@p"]);
  assert.deepEqual(dormant.map((a) => a.id), ["legal@shared", "qa@p"]);
  assert.equal(lively.agentHasRecordedWork(assigned), false);
  assert.equal(lively.agentHasActivity(assigned), true);
  assert.equal(lively.agentHasActivity(ghost), false);
  assert.equal(lively.agentHasActivity(worker), true);
});

test("ask bar: the spokesperson role answers, busiest agent otherwise", () => {
  const eng = agent({ id: "eng@p", role: "engineer", status: "running", live_run: { started_at: "2026-12-14T17:30:00.000Z", decision_summary: "Fix CI" } });
  const po = agent({ id: "po@p", role: "product_owner", status: "available" });
  const mgr = agent({ id: "mgr@p", role: "manager", status: "available" });
  assert.equal(lively.crewInterlocutor([eng, po, mgr]).id, "po@p");
  assert.equal(lively.crewInterlocutor([eng, mgr]).id, "mgr@p");
  assert.equal(lively.crewInterlocutor([eng]).id, "eng@p");
  assert.equal(lively.crewInterlocutor([]), null);
});

test("ask bar targets: grouped by project, in presence order (Phase 3)", () => {
  const busy = agent({
    id: "eng@a",
    project: "a",
    role: "engineer",
    status: "running",
    live_run: { started_at: "2026-12-14T17:30:00.000Z", decision_summary: "Fix CI" },
  });
  const idleA = agent({ id: "po@a", project: "a", role: "product_owner", status: "available" });
  const onlyB = agent({ id: "eng@b", project: "b", role: "engineer", status: "available" });
  const shared = agent({ id: "legal@shared", project: null, role: "legal", status: "available" });
  const groups = lively.askTargetGroups([idleA, onlyB, shared, busy]);
  const plain = (v) => JSON.parse(JSON.stringify(v));
  // Every agent appears exactly once.
  const all = groups.flatMap((g) => g.agents.map((a) => a.id)).sort();
  assert.deepEqual(plain(all), ["eng@a", "eng@b", "legal@shared", "po@a"]);
  // Groups keyed by project, shared agents under null.
  const byProject = new Map(groups.map((g) => [g.project, g.agents.map((a) => a.id)]));
  assert.deepEqual(plain(byProject.get("b")), ["eng@b"]);
  assert.deepEqual(plain(byProject.get(null)), ["legal@shared"]);
  // Inside a group the running member leads (presence order).
  assert.equal(byProject.get("a")[0], "eng@a");
  // A single-project tenant gets exactly one group (flat picker).
  assert.equal(lively.askTargetGroups([idleA, busy]).length, 1);
  assert.deepEqual(plain(lively.askTargetGroups([])), []);
});

test("instructions card only claims projects with guidance actually written", () => {
  const out = lively.instructedProjects([
    { project: "a", name: "A", guidance: "Focus on checkout." },
    { project: "b", name: "B", guidance: "   " },
    { project: "c", name: "C", guidance: "" },
  ]);
  assert.deepEqual(out.map((p) => p.project), ["a"]);
});

test("waiting questions: only the waiting statuses count (Phase 2 live digest)", () => {
  const total = lively.waitingQuestionTotal([
    { status: "open" },
    { status: "escalated" },
    { status: "asked" },
    { status: "dropped" }, // listed by /api/questions, not waiting
    { status: "answered" },
  ]);
  assert.equal(total, 3);
});

test("parity guard: the new Home keeps every surface it had (#347 constraint)", () => {
  const home = fs.readFileSync(path.join(__dirname, "../app/hq/page.tsx"), "utf8");
  for (const marker of [
    "<Sidebar",
    "<NeedsYouStrip",
    "<Floor",
    "<HeroEvent",
    "<CompanyBenchMeetings",
    'id="activity"',
    // the redesign's additions
    "<AwayDigest",
    "<PresenceStrip",
    "<InstructionsCard",
    "<NewSinceVisit",
    "<PendingDecisions",
    "<LaneBoard",
    "<LaunchSetupCard",
  ]) {
    assert.ok(home.includes(marker), `Home must still render ${marker}`);
  }
  const shell = fs.readFileSync(path.join(__dirname, "../components/shell/ConsoleShell.tsx"), "utf8");
  for (const dest of ["/hq/decisions", "/hq/crew", "/hq/sprint", "/hq/prs", "/hq/roster", "/hq/meetings", "/hq/sentry", "/hq/replay"]) {
    assert.ok(shell.includes(`"${dest}"`), `nav must keep ${dest}`);
  }
});


test("#425 routine activity is visible even with no merges, findings or failures", () => {
  const since = new Date(NOW.getTime() - 5 * 3600_000).toISOString();
  const events = [ev(2, "sprint_skipped", 1), ev(1, "crew_finished", 2), ev(99, "crew_started", 6)];
  const d = lively.digestSince(events, needsYou, [], cost, health, since, NOW);
  assert.equal(d.prsMerged + d.findings + d.failures, 0);
  assert.equal(d.newEventCount, 2);
  assert.equal(d.cutoffIso, since);
  assert.deepEqual(Array.from(lively.activitySince(events, d.cutoffIso), e => e.id), [2, 1]);
});

test("#425 all-new and first-visit feeds use the timestamp cutoff even without an older event", () => {
  const events = [ev(3, "job_succeeded", 1), ev(2, "crew_finished", 2)];
  const d = lively.digestSince(events, needsYou, [], cost, health, null, NOW);
  assert.equal(d.watermarkEventId, null);
  assert.equal(d.newEventCount, 2);
  const cutoff = d.cutoffIso;
  assert.equal(lively.activitySince([...events, ev(99, "crew_started", 24)], cutoff).length, 2);
});

test("#425 Home digest, feed count and row highlights share the bounded live events", () => {
  const read = (file) => fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const home = read("app/hq/page.tsx");
  const digest = read("components/home/AwayDigest.tsx");
  const feed = read("components/home/NewSinceVisit.tsx");
  const river = read("components/river/River.tsx");
  assert.match(home, /listRecentEvents\(\{ limit: 200, windowMinutes: 24 \* 60 \}\)/);
  assert.match(home, /initial=\{awayEvents\} cutoffIso=\{digest.cutoffIso\}/);
  assert.match(home, /sinceIso=\{digest.cutoffIso\}/);
  for (const source of [digest, feed, river]) {
    assert.match(source, /limit=200&window_minutes=1440/);
  }
  for (const source of [digest, feed]) {
    assert.match(source, /queryKey: \["events", "live"\]/);
  }
  assert.match(digest, /digest.newEventCount/);
  assert.match(digest, /selected highlights, not a total of all activity/);
  assert.match(feed, /activitySince\(events, cutoffIso\)/);
  assert.match(feed, /highlightIds=\{highlightIds\}/);
  assert.doesNotMatch(river, /highlightAfterId/);
});
