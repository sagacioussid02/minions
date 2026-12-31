/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 3: Activity with signal. The hourly scrum pairs collapse into
// one expandable group; decisions, PRs, failures and questions never roll
// up; rows show the summary the payload actually carries and nothing else;
// and the Phase 2 evidence expanders render on the PR/failure rows they
// were built for (fixtures here, because the live feed currently has no
// such rows — which is exactly why their absence went unnoticed).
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

const BASE = new Date("2026-12-15T13:00:00.000Z").getTime();
const ev = (id, event, minsAgo, over = {}) => ({
  id,
  ts: new Date(BASE - minsAgo * 60_000).toISOString(),
  event,
  project: "hello-minions",
  role: null,
  decision_id: null,
  decision_summary: null,
  crew: null,
  run_id: null,
  error: null,
  payload: null,
  ...over,
});

/** One scrum run as the feed receives it: the job row, then the notes row. */
const scrumPair = (n, minsAgo, summary) => [
  ev(100 + n * 2, "job_succeeded", minsAgo, {
    crew: "scrum",
    payload: { kind: "scrum", outcome: "recorded" },
  }),
  ev(101 + n * 2, "scrum_created", minsAgo, {
    crew: "scrum",
    role: "product_owner",
    run_id: `scrum-hello-minions-${n}`,
    decision_id: `rec-${n}`,
    payload: { summary },
  }),
];

test("a wall of scrum pairs collapses into one ritual group", () => {
  const events = [0, 1, 2, 3, 4].flatMap((n) =>
    scrumPair(n, n * 60, `hello-minions scrum: ${n} blockers`),
  );
  const feed = grouping.rollUpRituals(grouping.groupByRun(events));
  assert.equal(feed.length, 1);
  const g = feed[0];
  assert.equal(g.kind, "ritual");
  assert.equal(g.label, "Scrum");
  assert.equal(g.runs, 5);
  assert.equal(g.events.length, 10);
  // Order is preserved inside the group, newest first.
  assert.equal(g.events[0].id, 100);
  assert.equal(g.events[g.events.length - 1].id, 109);
});

test("one scrum pair stays as individual rows — it is news, not a pattern", () => {
  const events = scrumPair(0, 0, "hello-minions scrum: 0 blockers");
  const feed = grouping.rollUpRituals(grouping.groupByRun(events));
  assert.equal(feed.length, 2);
  assert.ok(feed.every((g) => g.kind === "single"));
});

test("decisions, PRs, failures and questions are never rolled up and break a ritual run", () => {
  const events = [
    ...scrumPair(0, 0, "s0"),
    ...scrumPair(1, 60, "s1"),
    ev(50, "decision_submitted", 90, { decision_summary: "Add a LICENSE file" }),
    ev(51, "pr_merged", 120, { payload: { pr_url: "https://github.com/o/r/pull/9" } }),
    ev(52, "crew_failed", 150, { error: "boom" }),
    ev(53, "question_submitted", 180, {}),
    ...scrumPair(2, 240, "s2"),
    ...scrumPair(3, 300, "s3"),
  ];
  const feed = grouping.rollUpRituals(grouping.groupByRun(events));
  // The four signal events keep their own rows, in place.
  assert.deepEqual(
    JSON.parse(JSON.stringify(feed.filter((g) => g.kind === "single").map((g) => g.event.event))),
    ["decision_submitted", "pr_merged", "crew_failed", "question_submitted"],
  );
  // The scrum runs on either side roll up among themselves — and no
  // ritual group ever contains a signal event.
  const rituals = feed.filter((g) => g.kind === "ritual");
  assert.equal(rituals.length, 2);
  for (const g of rituals) {
    assert.ok(
      g.events.every((e) => e.event === "scrum_created" || e.event === "job_succeeded"),
    );
  }
  // Order is stable: first ritual group, the four signal rows, second group.
  assert.deepEqual(
    JSON.parse(JSON.stringify(feed.map((g) => g.kind))),
    ["ritual", "single", "single", "single", "single", "ritual"],
  );
});

test("eventSummary returns only what the payload carries", () => {
  const [jobRow, notesRow] = scrumPair(0, 0, "hello-minions scrum: 2 blockers — CI is red. Next: fix CI");
  assert.equal(
    renderer.eventSummary(notesRow),
    "hello-minions scrum: 2 blockers — CI is red. Next: fix CI",
  );
  // The job row's payload holds kind/outcome only — no summary to show.
  assert.equal(renderer.eventSummary(jobRow), null);
  // A notes row written before summaries were attached: still null.
  assert.equal(
    renderer.eventSummary(ev(7, "scrum_created", 0, { payload: {} })),
    null,
  );
  // Decisions carry their summary on the event itself.
  assert.equal(
    renderer.eventSummary(ev(8, "decision_submitted", 0, { decision_summary: "Add a LICENSE file" })),
    "Add a LICENSE file",
  );
  assert.equal(renderer.eventSummary(ev(9, "pr_merged", 0, { payload: {} })), null);
});

test("deepLinks name what they open: scrum notes, not a bare hash", () => {
  const [, notesRow] = scrumPair(0, 0, "s");
  assert.deepEqual(JSON.parse(JSON.stringify(renderer.deepLinks(notesRow))), [
    { label: "Scrum notes", href: "/hq/decisions/rec-0" },
  ]);
  const decision = ev(3, "decision_submitted", 0, { decision_id: "abcd1234ef" });
  assert.deepEqual(JSON.parse(JSON.stringify(renderer.deepLinks(decision))), [
    { label: "Decision", href: "/hq/decisions/abcd1234ef" },
  ]);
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

test("rendered feed: PR and failure rows show their 'Show me why' expander", () => {
  const River = loadRiver();
  const pr = ev(1, "pr_merged", 5, {
    role: "engineer",
    payload: { pr_url: "https://github.com/o/r/pull/9" },
  });
  const failure = ev(2, "crew_failed", 10, {
    role: "engineer",
    crew: "engineer",
    error: "TypeError: cannot read properties of undefined",
  });
  const html = renderToStaticMarkup(React.createElement(River, { initial: [pr, failure] }));
  // Both claim classes render the evidence panel (a <details> disclosure).
  assert.equal((html.match(/Show me why/g) ?? []).length, 2);
  assert.match(html, /Why this counts as merged/);
  assert.match(html, /Why this counts as a failure/);
  // And the strong-treatment chips are on the rows.
  assert.match(html, /Pull request/);
  assert.match(html, /Failed/);
});

test("rendered feed: the scrum wall becomes one 'ran N times' group with the latest summary", () => {
  const River = loadRiver();
  const events = [0, 1, 2, 3].flatMap((n) =>
    scrumPair(n, n * 60, `hello-minions scrum: ${n} blockers`),
  );
  const html = renderToStaticMarkup(React.createElement(River, { initial: events }));
  assert.match(html, /Scrum/);
  assert.match(html, /ran 4 times/);
  assert.match(html, /hello-minions scrum: 0 blockers/);
  // The individual bookkeeping sentences are behind the expander, not the wall.
  assert.equal((html.match(/published scrum notes/g) ?? []).length, 0);
});

// #802: the same tenant can have different live and historical row counts.
// Both headers must make the actual query window and returned-row cap clear.
test("Activity and Replay identify their distinct windows and returned row counts", () => {
  const River = loadRiver();
  const all = Array.from({ length: 90 }, (_, i) =>
    ev(i + 1, "pr_merged", i * 7, { payload: { pr_url: "https://github.com/o/r/pull/9" } }),
  );
  const live = renderToStaticMarkup(React.createElement(River, { initial: all }));
  const replay = renderToStaticMarkup(React.createElement(River, {
    initial: all.slice(0, 9),
    referenceNow: new Date(BASE).toISOString(),
  }));
  assert.match(live, /Live · last 24 hours at the most recent read/);
  assert.match(live, /Up to 200 event records/);
  assert.match(live, /Showing 90 event records · 90 feed items after grouping/);
  assert.doesNotMatch(live, /60 minutes ending at/);
  assert.match(replay, /Replay · 60 minutes ending at the selected replay time/);
  assert.match(replay, /Up to 200 event records/);
  assert.match(replay, /Showing 9 event records · 9 feed items after grouping/);
  assert.doesNotMatch(replay, /last 24 hours/);
});

test("the feed labels event records separately from grouped items, including empty and singular", () => {
  const River = loadRiver();
  const events = [0, 1, 2, 3].flatMap((n) =>
    scrumPair(n, n * 10, `hello-minions scrum: ${n} blockers`),
  );
  const grouped = renderToStaticMarkup(React.createElement(River, {
    initial: events,
    referenceNow: new Date(BASE).toISOString(),
  }));
  assert.match(grouped, /Showing 8 event records · 1 feed item after grouping/);
  const one = renderToStaticMarkup(React.createElement(River, { initial: [ev(1, "pr_merged", 1)] }));
  assert.match(one, /Showing 1 event record · 1 feed item after grouping/);
  const empty = renderToStaticMarkup(React.createElement(River, {
    initial: [],
    referenceNow: new Date(BASE).toISOString(),
  }));
  assert.match(empty, /Showing 0 event records · 0 feed items after grouping/);
  assert.match(empty, /60 minutes ending at the selected replay time/);
  assert.match(empty, /Up to 200 event records/);
});

test("Activity scope copy agrees with the bounded entry points and their queries", () => {
  const read = (file) => fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  assert.match(read("app/hq/page.tsx"), /listRecentEvents\(\{ limit: 200, windowMinutes: 24 \* 60 \}\)/);
  assert.match(read("components/river/River.tsx"), /limit=200&window_minutes=1440/);
  assert.match(read("components/home/NewSinceVisit.tsx"), /limit=200&window_minutes=1440/);
  assert.match(read("app/hq/replay/page.tsx"), /listRecentEventsAt\(cutoff, 200\)/);
  assert.match(read("lib/queries-asof.ts"), /activity_log\.ts <= \$\{asOf\}::timestamptz/);
  assert.match(read("lib/queries-asof.ts"), /activity_log\.ts > \$\{asOf\}::timestamptz - INTERVAL '60 minutes'/);
  assert.match(read("lib/queries-asof.ts"), /LIMIT \$\{limit\}/);
});
