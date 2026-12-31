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
    require: (name) => {
      if (name === "./runs" && !(name in imports) && imports["./db"]) return load("lib/runs.ts", { "./db": imports["./db"] });
      return name in imports ? imports[name] : require(name);
    },
  });
  return exports;
}

const roles = load("lib/roles.ts");
const team = load("lib/team.ts", {
  "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") },
});
const roster = load("lib/roster.ts", { "./team": team });
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": ep });
const grouping = load("lib/stage-grouping.ts");
const evidence = load("lib/evidence.ts", { "./sentry": load("lib/sentry.ts") });
const tenant = { getTenantId: async () => "tenant-a", getCurrentTenant: async () => ({ tenant_id: "tenant-a", founder: false }) };
const timestamp = new Date("2026-12-05T14:00:00Z");
const error = "Connection unexpectedly closed while planning.\nRetry details are available here.";
const row = {
  project: "demo-site", role: "manager", last_event_at: timestamp,
  last_event: "crew_failed", last_error: error, last_decision_id: null,
  errored_recently: true, cost_today_usd: 0, in_flight: false,
  display_name: null, last_output: "crew_failed", live_run_id: null,
  live_crew: null, live_project: null, live_decision_id: null,
  live_decision_summary: null, live_started_at: null, status: "available", detail: null,
};

test("live and replay role reads retain the failed run's stored error", async () => {
  let call = 0;
  const sql = async (strings, ...values) => {
    const query = strings.join("?");
    assert.ok(values.includes("tenant-a"));
    if (/SUM\((c\.)?cost_usd\)/.test(query)) return []; // today's spend, from lib/runs.ts
    if (query.includes("FROM project_settings")) return []; // no team chosen (team-presets)
    call += 1;
    if (call === 1) {
      assert.match(query, /ARRAY_AGG\(error ORDER BY ts DESC, event_id DESC\)/);
      assert.match(query, /last_event NOT IN \('crew_finished', 'crew_failed'\)/);
      return [row];
    }
    if (call === 2) {
      assert.match(query, /ranked\.error/);
      return [{ project: row.project, role: row.role, ts: timestamp, event: row.last_event,
        decision_id: null, error, payload: {}, decision_summary: null }];
    }
    return [{ project: row.project }];
  };
  const live = load("lib/queries.ts", {
    "./incident-brief": load("lib/incident-brief.ts", { "./error-presentation": load("lib/error-presentation.ts"), "./time-format": load("lib/time-format.ts") }), "./pr-verification": load("lib/pr-verification.ts"),
    "./db": { sql: () => sql }, "./tenant": tenant, "./roles": roles,
    "./activity-renderer": renderer, "./error-presentation": ep, "./card-plan": load("lib/card-plan.ts"), "./roster": roster, "./agent-activity": load("lib/agent-activity.ts"), "./agent-work": load("lib/agent-work.ts"), "./schemas": {},
    "./meetings/rituals": {}, "./meetings/format": {}, "./sentry": load("lib/sentry.ts"),
    "./settings": load("lib/settings.ts"), "./team": team,
  });
  const agent = (await live.listActiveAgents()).find((item) => item.id === "manager@demo-site");
  assert.equal(agent.last_error, error);
  assert.ok(agent.recent_events[0].detail.includes(error)); // #335: the error is the detail line

  const replay = load("lib/queries-asof.ts", {
    "./db": { sql: () => async (strings, ...values) => {
      assert.ok(values.includes("tenant-a"));
      const query = strings.join("?");
      if (query.includes("FROM tenant_projects")) return [{ project: row.project }];
      assert.match(query, /ARRAY_AGG\(error ORDER BY ts DESC, event_id DESC\)/);
      return [row];
    } },
    "./tenant": tenant, "./roles": roles, "./activity-renderer": renderer,
    "./queries": live, "./roster": roster, "./team": team, "./agent-activity": load("lib/agent-activity.ts"), "./agent-work": load("lib/agent-work.ts"),
  });
  const past = (await replay.listActiveAgentsAt(new Date("2026-12-05T14:01:00Z")))
    .find((item) => item.id === "manager@demo-site");
  assert.ok(past);
  assert.equal(past.last_event, "crew_failed");
  assert.equal(past.last_error, error);
  const finished = (await load("lib/queries-asof.ts", {
    "./db": { sql: () => async () => [{ ...row, last_event: "crew_finished" }] },
    "./tenant": tenant, "./roles": roles, "./activity-renderer": renderer, "./queries": live,
    "./roster": roster, "./team": team, "./agent-activity": load("lib/agent-activity.ts"), "./agent-work": load("lib/agent-work.ts"),
  }).listActiveAgentsAt(new Date("2026-12-05T14:01:00Z")))
    .find((item) => item.id === "manager@demo-site");
  assert.ok(finished);
  assert.equal(finished.last_error, null);
});

test("a failed role card renders the complete error", () => {
  const floor = load("components/floor/Floor.tsx", {
    "@tanstack/react-query": { useQuery: () => ({ data: {} }) },
    "@/lib/roles": roles,
    "@/lib/project-color": { colorFor: () => "red" },
    "@/lib/recency": { vitalityFromAge: () => ({ filter: "", brightness: 1, level: "live", showPulse: false }) },
    "@/lib/pools": {},
    "@/lib/lively-home": { crewCounts: () => ({ total: 0, acted: 0, dormant: 0 }) },
    "@/lib/roster-capacity": load("lib/roster-capacity.ts"),
    "@/lib/vocabulary": load("lib/vocabulary.ts"),
    "@/lib/agent-work": load("lib/agent-work.ts"),
    "@/components/agents/WorkList": { WorkList: () => null },
    "@/components/floor/PoolCapacitySummary": {},
    "@/lib/presence/use-presence-feed": {},
    "@/components/Avatar": { Avatar: () => null },
  }, "\nexports.testAgentCard = AgentCard; exports.testProjectTile = ProjectTile;");
  const agent = {
    ...row, id: "manager@demo-site", role_tier: "engineering", seats: 1,
    last_event_at: timestamp.toISOString(), recent_events: [], live_run: null,
  };
  const html = renderToStaticMarkup(React.createElement(floor.testAgentCard, {
    agent, projectColor: "red", refMs: timestamp.getTime(), onSelect: () => {}, spotlighted: false,
  }));
  assert.ok(html.includes(error));
  const pod = renderToStaticMarkup(React.createElement(floor.testProjectTile, {
    project: row.project, members: [agent], selected: false, onClick: () => {},
  }));
  assert.ok(pod.includes(error));
});

test("grouped and single failed activity entries show the error without expansion", () => {
  const river = load("components/river/River.tsx", {
    "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
    "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData }) },
    "@/lib/activity-renderer": renderer, "@/lib/roles": roles,
    "@/lib/stage-grouping": grouping,
    "@/lib/evidence": evidence,
  });
  const event = {
    id: 2, ts: timestamp.toISOString(), event: "crew_failed", project: row.project,
    role: "manager", decision_id: null, decision_summary: null, crew: "planning",
    run_id: "run-1", error, payload: {},
  };
  const start = { ...event, id: 1, event: "crew_started", error: null };
  const grouped = renderToStaticMarkup(React.createElement(river.River, { initial: [event, start] }));
  assert.ok(grouped.includes(error));
  assert.match(grouped, /failed/);
  const single = renderToStaticMarkup(React.createElement(river.River, { initial: [event] }));
  assert.ok(single.includes(error));
});
