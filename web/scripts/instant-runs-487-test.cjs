/* eslint-disable @typescript-eslint/no-require-imports */
// #487: Sub-second runs are recorded and displayed as work. A crew run
// that finishes in under a second and records nothing between its start
// and finish — no PR, no event, no output — did no work the feed can
// show. Such a run is classified `instant`: its Activity row says it
// ended with no work recorded (never "worked for under a second"), and
// it never rolls up as work. A fast run that DID record something keeps
// its "worked for" headline — speed alone is not the defect.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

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
const grouping = load("lib/stage-grouping.ts");
const prettyLabelFor = (id) => roles.prettyRole(id);

const BASE = new Date("2026-12-17T23:30:00.000Z").getTime();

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

/** The founder-feed shape from #487: Noor's Decision run, start+finish only. */
function instantRun(id0, runId, endMs, durMs) {
  const started = ev(id0 + 1, "crew_started", endMs - durMs, {
    crew: "security_champion",
    project: "Demo",
    run_id: runId,
    decision_id: "dec-487",
    decision_summary: "A question for the crew",
    payload: { agents: ["security_champion"] },
  });
  const finished = ev(id0, "crew_finished", endMs, {
    crew: "security_champion",
    project: "Demo",
    run_id: runId,
    decision_id: "dec-487",
    decision_summary: "A question for the crew",
    payload: { agents: ["security_champion"] },
  });
  return [finished, started];
}

const groupOf = (events, now = BASE) => grouping.groupByRun(events, now)[0];
const feedOf = (events, now = BASE) =>
  grouping.rollUpRuns(grouping.rollUpRituals(grouping.groupByRun(events, now)));

test("a sub-second start/finish pair is instant, not work", () => {
  const g = groupOf(instantRun(10, "run-noor-1", BASE - 60_000, 0));
  assert.equal(g.kind, "run");
  assert.equal(g.failed, false);
  assert.equal(g.live, false);
  assert.equal(g.instant, true);
  const headline = grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE });
  assert.equal(
    headline.text,
    "Security Champion @ Demo — ended in under a second — no work recorded · for A question for the crew",
  );
  assert.ok(!headline.text.includes("worked for"));
});

test("a 999ms start/finish pair is still instant; 1000ms is work", () => {
  const under = groupOf(instantRun(20, "run-999", BASE - 60_000, 999));
  assert.equal(under.instant, true);
  const at = groupOf(instantRun(22, "run-1000", BASE - 60_000, 1000));
  assert.equal(at.instant, false);
  assert.equal(
    grouping.runHeadline(at, { labelFor: prettyLabelFor, nowMs: BASE }).text,
    "Security Champion @ Demo — worked for 1 second · for A question for the crew",
  );
});

test("a sub-second run that recorded work between start and finish is work", () => {
  const endMs = BASE - 60_000;
  const events = [
    ev(32, "crew_finished", endMs, {
      crew: "engineer",
      run_id: "run-fast",
      payload: { agents: ["engineer"] },
    }),
    ev(31, "pr_opened", endMs - 100, {
      crew: "engineer",
      run_id: "run-fast",
      payload: { agents: ["engineer"] },
    }),
    ev(30, "crew_started", endMs - 400, {
      crew: "engineer",
      run_id: "run-fast",
      payload: { agents: ["engineer"] },
    }),
  ];
  const g = groupOf(events);
  assert.equal(g.kind, "run");
  assert.equal(g.instant, false);
  assert.equal(
    grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE }).text,
    "Engineer @ Demo — worked for under a second",
  );
});

test("a failed instant run stays failed — the error is the reason", () => {
  const endMs = BASE - 60_000;
  const events = [
    ev(41, "crew_failed", endMs, {
      crew: "engineer",
      run_id: "run-fail-fast",
      error: "boom: it broke",
      payload: { agents: ["engineer"] },
    }),
    ev(40, "crew_started", endMs - 200, {
      crew: "engineer",
      run_id: "run-fail-fast",
      payload: { agents: ["engineer"] },
    }),
  ];
  const g = groupOf(events);
  assert.equal(g.failed, true);
  assert.equal(g.instant, false);
  assert.equal(
    grouping.runHeadline(g, { labelFor: prettyLabelFor, nowMs: BASE }).text,
    "Engineer @ Demo — failed",
  );
});

test("a live run is never instant, however young", () => {
  const started = ev(50, "crew_started", BASE - 200, {
    crew: "engineer",
    run_id: "run-live-young",
    payload: { agents: ["engineer"] },
  });
  const g = groupOf([started]);
  assert.equal(g.kind, "run");
  assert.equal(g.live, true);
  assert.equal(g.instant, false);
});

test("instant runs never roll up as work, however often they repeat", () => {
  const events = [
    ...instantRun(60, "run-noor-a", BASE - 60_000, 0),
    ...instantRun(62, "run-noor-b", BASE - 3_600_000, 300),
    ...instantRun(64, "run-noor-c", BASE - 7_200_000, 800),
  ];
  // Decision-linked runs never rolled up even before #487; drop the
  // decision link so only `instant` can keep them apart.
  for (const e of events) {
    e.decision_id = null;
    e.decision_summary = null;
  }
  const feed = feedOf(events);
  assert.equal(feed.length, 3);
  assert.ok(feed.every((g) => g.kind === "run" && g.instant));
});
