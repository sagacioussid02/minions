/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 3, chunk 5: Activity run rows explain themselves. A run
// group header is a deducible sentence — the agents by the name the
// owner knows, the crew and project, the run's state, and the Decision
// it served when it served one — and durations are plain words ("under
// a second", never "instant"). Repeated finished runs of the same crew
// roll up like rituals do; live, failed and decision-linked runs never
// do. What a run produced is never stated: crew runs record no outcome
// text, and the headline does not invent one.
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
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const roles = load("lib/roles.ts");
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"),
  "./roles": roles,
  "./error-presentation": ep,
});
const grouping = load("lib/stage-grouping.ts");
const evidence = load("lib/evidence.ts", { "./sentry": load("lib/sentry.ts") });

// "Now" for every fixture: run groups are derived against this instant.
const BASE = new Date("2026-12-15T15:30:00.000Z").getTime();

const ev = (id, event, tsMs, over = {}) => ({
  id,
  ts: new Date(tsMs).toISOString(),
  event,
  project: "Demo",
  role: null,
  decision_id: null,
  decision_summary: null,
  crew: null,
  run_id: null,
  error: null,
  payload: null,
  ...over,
});

/** One crew run as the feed receives it, newest first: finish, then start. */
function crewRun(id0, runId, endMs, durMs, opts = {}) {
  const {
    crew = "security",
    project = "Demo",
    agents = ["security_champion"],
    decision = null,
    fail = false,
  } = opts;
  const started = ev(id0 + 1, "crew_started", endMs - durMs, {
    crew,
    project,
    run_id: runId,
    decision_id: decision?.id ?? null,
    decision_summary: decision?.summary ?? null,
    payload: { agents },
  });
  const finished = fail
    ? ev(id0, "crew_failed", endMs, {
        crew,
        project,
        run_id: runId,
        error: "boom: it broke",
        payload: { agents },
      })
    : ev(id0, "crew_finished", endMs, {
        crew,
        project,
        run_id: runId,
        payload: { agents },
      });
  return [finished, started];
}

const feedOf = (events, now = BASE) =>
  grouping.rollUpRuns(grouping.rollUpRituals(grouping.groupByRun(events, now)));

const groupOf = (events, now = BASE) => grouping.groupByRun(events, now)[0];

/** River's resolver with no roster names loaded: prettied roles. */
const prettyLabelFor = (id) => roles.prettyRole(id);
/** River's resolver on Home, where the roster's display names are known. */
const namedLabelFor = (id) =>
  ({ principal_engineer: "Kira" })[id] ?? roles.prettyRole(id);

test("formatDuration speaks plainly — and never says 'instant'", () => {
  assert.equal(grouping.formatDuration(0), "under a second");
  assert.equal(grouping.formatDuration(400), "under a second");
  assert.equal(grouping.formatDuration(999), "under a second");
  assert.equal(grouping.formatDuration(1000), "1 second");
  assert.equal(grouping.formatDuration(45_000), "45 seconds");
  assert.equal(grouping.formatDuration(60_000), "1 minute");
  assert.equal(grouping.formatDuration(180_000), "3 minutes");
  assert.equal(grouping.formatDuration(3_600_000), "1 hour");
  assert.equal(grouping.formatDuration(7_200_000), "2 hours");
  for (const ms of [0, 500, 5_000, 300_000, 9_000_000]) {
    assert.ok(!grouping.formatDuration(ms).includes("instant"));
    assert.ok(!/^\d+[smh]$/.test(grouping.formatDuration(ms)));
  }
});

test("headline names the agents by display name, then the crew and project", () => {
  const events = crewRun(10, "run-1", BASE - 600_000, 180_000, {
    crew: "engineering",
    project: "hello-minions",
    agents: ["principal_engineer", "engineer"],
  });
  const g = groupOf(events);
  assert.equal(g.kind, "run");
  assert.deepEqual(JSON.parse(JSON.stringify(g.agents)), [
    "principal_engineer",
    "engineer",
  ]);
  const headline = grouping.runHeadline(g, { labelFor: namedLabelFor, nowMs: BASE });
  assert.equal(
    headline.text,
    "Kira, Engineer (Engineering) @ hello-minions — worked for 3 minutes",
  );
  assert.equal(headline.decisionId, null);
});

test("headline falls back to prettied roles, and a crew that is its own agent is named once", () => {
  const events = crewRun(20, "run-2", BASE - 600_000, 400, {
    crew: "security_champion",
    agents: ["security_champion"],
  });
  const g = groupOf(events);
  const headline = grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE });
  // #487: this start/finish pair recorded nothing in between, so it is
  // not work — the instant-run wording is pinned in instant-runs-487-test.
  assert.equal(
    headline.text,
    "Security Champion @ Demo — ended in under a second — no work recorded",
  );
});

test("a live run claims no duration — it says when it started", () => {
  const started = ev(30, "crew_started", BASE - 300_000, {
    crew: "engineering",
    project: "hello-minions",
    run_id: "run-live",
    payload: { agents: ["engineer"] },
  });
  const g = groupOf([started]);
  assert.equal(g.kind, "run");
  assert.equal(g.live, true);
  assert.equal(
    grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE }).text,
    "Engineer (Engineering) @ hello-minions — working now · started 5 minutes ago",
  );
  const fresh = ev(31, "crew_started", BASE - 200, {
    crew: "engineering",
    project: "hello-minions",
    run_id: "run-live-2",
    payload: { agents: ["engineer"] },
  });
  const g2 = groupOf([fresh]);
  assert.equal(
    grouping.runHeadline(g2, { labelFor: prettyLabelFor, nowMs: BASE }).text,
    "Engineer (Engineering) @ hello-minions — working now · just started",
  );
});

test("a failed run's headline says failed; the error stays the row's own text", () => {
  const events = crewRun(40, "run-3", BASE - 600_000, 120_000, { fail: true });
  const g = groupOf(events);
  assert.equal(g.failed, true);
  const headline = grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE });
  assert.equal(headline.text, "Security Champion (Security) @ Demo — failed");
});

test("a decision-linked run names the Decision it served", () => {
  const events = crewRun(50, "run-4", BASE - 600_000, 240_000, {
    crew: "planning",
    project: "hello-minions",
    agents: ["product_owner", "manager"],
    decision: { id: "7ca0dac6", summary: "Sprint 23 proposal for hello-minions" },
  });
  const g = groupOf(events);
  assert.equal(g.decision_id, "7ca0dac6");
  assert.equal(g.decision_summary, "Sprint 23 proposal for hello-minions");
  const headline = grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE });
  assert.equal(
    headline.text,
    "Product Owner, Manager (Planning) @ hello-minions — worked for 4 minutes · for Sprint 23 proposal for hello-minions",
  );
  assert.equal(headline.decisionId, "7ca0dac6");
});

test("three identical finished runs roll up into one group", () => {
  const events = [
    ...crewRun(60, "r-a", BASE - 60_000, 30_000),
    ...crewRun(62, "r-b", BASE - 3_600_000, 30_000),
    ...crewRun(64, "r-c", BASE - 7_200_000, 30_000),
  ];
  const feed = feedOf(events);
  assert.equal(feed.length, 1);
  const g = feed[0];
  assert.equal(g.kind, "runs");
  assert.equal(g.runs, 3);
  assert.equal(g.groups.length, 3);
  assert.equal(g.crew, "security");
  assert.equal(g.project, "Demo");
});

test("two identical finished runs stay individual — a pair is not yet a pattern", () => {
  const events = [
    ...crewRun(70, "r-a", BASE - 60_000, 30_000),
    ...crewRun(72, "r-b", BASE - 3_600_000, 30_000),
  ];
  const feed = feedOf(events);
  assert.equal(feed.length, 2);
  assert.ok(feed.every((g) => g.kind === "run"));
});

test("failed, decision-linked and live runs never roll up — and break a run of runs", () => {
  const plain = (id0, runId, endMs) => crewRun(id0, runId, endMs, 30_000);
  const cases = {
    failed: crewRun(90, "r-x", BASE - 1_800_000, 30_000, { fail: true }),
    decision: crewRun(90, "r-x", BASE - 1_800_000, 30_000, {
      decision: { id: "d-1", summary: "Sprint 23 proposal" },
    }),
    live: [
      ev(90, "crew_started", BASE - 120_000, {
        crew: "security",
        project: "Demo",
        run_id: "r-x",
        payload: { agents: ["security_champion"] },
      }),
    ],
    otherProject: crewRun(90, "r-x", BASE - 1_800_000, 30_000, { project: "Other" }),
  };
  for (const [name, breaker] of Object.entries(cases)) {
    const events = [
      ...plain(80, "r-1", BASE - 60_000),
      ...plain(82, "r-2", BASE - 900_000),
      ...breaker,
      ...plain(84, "r-3", BASE - 3_600_000),
      ...plain(86, "r-4", BASE - 5_400_000),
    ];
    const feed = feedOf(events);
    assert.ok(
      feed.every((g) => g.kind !== "runs"),
      `${name}: nothing rolls up around a ${name} run`,
    );
    assert.equal(feed.length, 5, `${name}: all five runs keep their rows`);
  }
});

function loadRiver() {
  return load("components/river/River.tsx", {
    "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
    "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData }) },
    "@/lib/activity-renderer": renderer,
    "@/lib/roles": roles,
    "@/lib/stage-grouping": grouping,
    "@/lib/evidence": evidence,
  }).River;
}

test("rendered feed: repeated runs become one 'ran N times' line naming the crew", () => {
  const River = loadRiver();
  const events = [
    ...crewRun(60, "r-a", BASE - 60_000, 30_000),
    ...crewRun(62, "r-b", BASE - 3_600_000, 30_000),
    ...crewRun(64, "r-c", BASE - 7_200_000, 30_000),
  ];
  const html = renderToStaticMarkup(React.createElement(River, { initial: events }));
  assert.match(html, /Security Champion/);
  assert.match(html, /ran 3 times/);
  // The individual run sentences sit behind the expander, not on the wall.
  assert.equal((html.match(/worked for/g) ?? []).length, 0);
});

test("rendered feed: a decision-linked run names its agents and links its Decision", () => {
  const River = loadRiver();
  const events = crewRun(50, "run-4", BASE - 600_000, 240_000, {
    crew: "planning",
    project: "hello-minions",
    agents: ["principal_engineer"],
    decision: { id: "7ca0dac6", summary: "Sprint 23 proposal for hello-minions" },
  });
  const html = renderToStaticMarkup(
    React.createElement(River, {
      initial: events,
      agentNames: { principal_engineer: "Kira" },
    }),
  );
  assert.match(html, /Kira/);
  assert.match(html, /for Sprint 23 proposal for hello-minions/);
  assert.match(html, /href="\/hq\/decisions\/7ca0dac6"/);
  assert.match(html, />Decision</);
});

test("rendered feed: a sub-second run with nothing recorded is not work (#487)", () => {
  const River = loadRiver();
  const events = crewRun(20, "run-2", BASE - 600_000, 400, {
    crew: "security_champion",
    agents: ["security_champion"],
  });
  const html = renderToStaticMarkup(React.createElement(River, { initial: events }));
  assert.match(html, /ended in under a second — no work recorded/);
  assert.ok(!html.includes("worked for"));
  assert.ok(!html.includes("instant"));
});
