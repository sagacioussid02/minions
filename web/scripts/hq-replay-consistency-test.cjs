/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const root = path.join(__dirname, "..");
const modulesDir = process.env.MINIONS_WEB_NODE_MODULES ?? path.join(root, "node_modules");
const ts = require(path.join(modulesDir, "typescript"));

function load(file, imports) {
  const source = fs.readFileSync(path.join(root, file), "utf8");
  const compiled = ts.transpileModule(source, {
    fileName: file.endsWith(".tsx") ? "test.tsx" : "test.ts",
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
    process: { env: {} },
    require: (name) => {
      if (name === "./runs" && !(name in imports) && imports["./db"]) return load("lib/runs.ts", { "./db": imports["./db"] });
      if (name in imports) return imports[name];
      return require(require.resolve(name, { paths: [modulesDir, __dirname] }));
    },
  });
  return exports;
}

function componentHooks() {
  let query;
  const react = {
    useEffect: () => {},
    useMemo: (callback) => callback(),
    useState: (initial) => [initial, () => {}],
  };
  const mocks = {
    react,
    "@tanstack/react-query": {
      useQuery: (options) => {
        query = options;
        return { data: options.initialData };
      },
    },
  };
  return { mocks, getQuery: () => query };
}

test("Replay Floor uses its server snapshot and cannot poll live agents", () => {
  const hooks = componentHooks();
  const mocks = {
    ...hooks.mocks,
    "@/lib/roles": {},
    "@/lib/project-color": { registerProjects: () => {} },
    "@/lib/recency": {},
    "@/lib/pools": { computePoolCapacity: () => [] },
    "@/lib/lively-home": {
      crewCounts: () => ({ total: 0, acted: 0, dormant: 0 }),
      // Floor now merges its rows through the shared overlay helper
      // (#797 r3); with no SSE in Replay the merge is the identity.
      applyPresenceOverlay: (agents) => agents,
      agentHasActivity: () => false,
    },
    "@/lib/roster-capacity": {
      buildRosterCapacity: () => [],
      buildAllocationRecommendations: () => [],
    },
    "@/lib/vocabulary": {},
    "@/components/agents/WorkList": {},
    "@/lib/presence/use-presence-feed": { usePresenceFeed: () => ({ byId: new Map() }) },
    "@/components/floor/PoolCapacitySummary": { PoolCapacitySummary: () => null },
    "@/components/Avatar": { Avatar: () => null },
  };
  const floor = load("components/floor/Floor.tsx", mocks).Floor;
  const asOf = "2026-12-05T13:00:00.000Z";
  floor({ initial: { agents: [] }.agents, referenceNow: asOf });
  const query = hooks.getQuery();
  assert.deepEqual(Array.from(query.queryKey), ["agents", asOf]);
  assert.equal(query.enabled, false);
  assert.equal(query.refetchInterval, false);

  floor({ initial: [], referenceNow: undefined });
  assert.equal(hooks.getQuery().enabled, true);
});

test("Replay activity uses an isolated snapshot query and never fetches live events", () => {
  const hooks = componentHooks();
  const river = load("components/river/River.tsx", {
    "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }),
    ...hooks.mocks,
    "@/lib/activity-renderer": {},
    "@/lib/roles": {},
    "@/lib/stage-grouping": {
      liveStartedEvents: () => [],
      groupByRun: () => [],
      rollUpRituals: (groups) => groups,
      rollUpRuns: (groups) => groups,
    },
    "@/lib/evidence": { eventEvidence: () => null },
  }).River;
  const asOf = "2026-12-05T13:00:00.000Z";
  river({ initial: [], referenceNow: asOf });
  const query = hooks.getQuery();
  assert.deepEqual(Array.from(query.queryKey), ["events", asOf]);
  assert.equal(query.enabled, false);
  assert.equal(query.refetchInterval, false);

  river({ initial: [], referenceNow: undefined });
  assert.equal(hooks.getQuery().enabled, true);
});

test("Replay events use a tenant-scoped 60-minute window and retain decision summaries", async () => {
  const asOf = new Date("2026-12-05T13:00:00.000Z");
  const ts = new Date("2026-12-05T12:45:00.000Z");
  let queryText = "";
  let boundValues = [];
  const sql = async (strings, ...values) => {
    queryText = strings.join("?");
    boundValues = values;
    if (queryText.includes("LEFT JOIN decisions d")) {
      return [{
        id: 8n, ts, event: "crew_failed", project: "demo-site", role: "manager",
        decision_id: "decision-1", decision_summary: "Fix issue one", crew: "planning",
        run_id: "run-1", error: "Connection unexpectedly closed", payload: {},
      }];
    }
    return [{ project: "demo-site" }];
  };
  const tenant = {
    getTenantId: async () => "tenant-a",
    getCurrentTenant: async () => ({ tenant_id: "tenant-a", founder: false }),
  };
  const team = load("lib/team.ts", { "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") } });
  const roster = load("lib/roster.ts", { "./team": team });
  const imports = {
    "./db": { sql: () => sql },
    "./schemas": {},
    "./roles": { tierFor: () => "engineering" },
    "./activity-renderer": { describe: () => "", deepLinks: () => [] },
    "./tenant": tenant,
    "./queries": { tenantSandboxLimits: async () => [], loadTeams: async () => ({}) },
    "./team": team,
    "./roster": roster, "./agent-activity": load("lib/agent-activity.ts", {}), "./agent-work": load("lib/agent-work.ts", {}),
  };
  const queries = load("lib/queries-asof.ts", imports);
  const result = await queries.listRecentEventsAt(asOf);
  assert.match(queryText, /activity_log\.tenant_id = \?/);
  assert.match(queryText, /activity_log\.ts <= \?::timestamptz/);
  assert.match(queryText, /activity_log\.ts > \?::timestamptz - INTERVAL '60 minutes'/);
  assert.match(queryText, /LEFT JOIN decisions d/);
  assert.ok(boundValues.includes("tenant-a"));
  assert.ok(boundValues.includes(asOf));
  assert.equal(result[0].decision_summary, "Fix issue one");
  assert.equal(result[0].error, "Connection unexpectedly closed");

  const managerRow = {
    project: "demo-site", role: "manager", last_event_at: ts,
    last_event: "crew_failed", last_decision_id: "decision-1", errored_recently: true,
  };
  const stateSql = async (strings, ...values) => {
    const query = strings.join("?");
    assert.ok(values.includes("tenant-a"));
    return query.includes("tenant_projects")
      ? [{ project: "demo-site" }]
      : [managerRow];
  };
  const replay = load("lib/queries-asof.ts", {
    ...imports,
    "./db": { sql: () => stateSql },
  });
  const agents = await replay.listActiveAgentsAt(asOf);
  assert.equal(agents.length, roster.configuredAgentRoster(["demo-site"]).length);
  const manager = agents.find((agent) => agent.id === "manager@demo-site");
  assert.equal(manager.last_event, "crew_failed");
  assert.equal(manager.status, "blocked");
  assert.ok(agents.some((agent) => agent.id === "product_owner@demo-site"));
  assert.ok(agents.some((agent) => agent.id === "ceo@shared"));
});

test("live HQ marks the latest failed run blocked like Replay does", async () => {
  const ts = new Date("2026-12-05T13:00:00.000Z");
  let liveQuery = "";
  const row = {
    project: "demo-site",
    role: "manager",
    last_event_at: ts,
    last_event: "crew_failed",
    last_decision_id: null,
    errored_recently: true,
    cost_today_usd: 0,
    in_flight: false,
    display_name: null,
    last_output: "crew_failed",
    live_run_id: null,
    live_crew: null,
    live_project: null,
    live_decision_id: null,
    live_decision_summary: null,
    live_started_at: null,
    status: "blocked",
    detail: "Last run failed",
  };
  const sql = async (strings) => {
    const query = strings.join("?");
    if (query.includes("all_events AS")) {
      liveQuery = query;
      return [row];
    }
    if (query.includes("agent_events AS")) return [];
    return [{ project: "demo-site" }];
  };
  const team = load("lib/team.ts", { "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") } });
  const roster = load("lib/roster.ts", { "./team": team });
  const live = load("lib/queries.ts", {
    "./incident-brief": load("lib/incident-brief.ts", { "./error-presentation": load("lib/error-presentation.ts"), "./time-format": load("lib/time-format.ts") }), "./pr-verification": load("lib/pr-verification.ts", {}),
    "./db": { sql: () => sql },
    "./tenant": {
      getTenantId: async () => "tenant-a",
      getCurrentTenant: async () => ({ tenant_id: "tenant-a", founder: false }),
    },
    "./roles": { tierFor: () => "engineering" },
    "./activity-renderer": { describe: () => "", deepLinks: () => [] },
    "./error-presentation": load("lib/error-presentation.ts", {}),
    "./card-plan": load("lib/card-plan.ts", {}),
    "./roster": roster, "./agent-activity": load("lib/agent-activity.ts", {}), "./agent-work": load("lib/agent-work.ts", {}),
    "./schemas": {},
    "./meetings/rituals": {}, "./meetings/format": {},
    "./sentry": load("lib/sentry.ts", {}),
    "./settings": load("lib/settings.ts", {}),
    "./team": team,
  });
  const manager = (await live.listActiveAgents()).find((agent) => agent.id === "manager@demo-site");
  assert.match(liveQuery, /WHEN r\.last_event = 'crew_failed' THEN 'blocked'/);
  assert.equal(manager.status, "blocked");
  assert.equal(manager.detail, "Last run failed");
});

test("Crew dashboard uses canonical live agent status instead of inferred issue state", async () => {
  const db = async (strings, ...values) => {
    assert.ok(values.includes("tenant-a"));
    const query = strings.join("?");
    if (query.includes("FROM agent_profiles")) {
      return [{ agent_id: "manager@demo-site", role: "manager", display_name: "M", specialties: [] }];
    }
    return [];
  };
  const crew = load("lib/crew-dashboard.ts", {
    "./db": { sql: () => db },
    "./tenant": { getTenantId: async () => "tenant-a" },
    "./queries": {
      listActiveAgents: async () => [{
        id: "manager@demo-site",
        status: "blocked",
        detail: "Last run failed",
      }],
    },
  });
  const dashboard = await crew.loadCrewDashboard();
  assert.equal(dashboard.projects[0].agents[0].status, "blocked");
  assert.equal(dashboard.projects[0].agents[0].status_detail, "Last run failed");
});

test("Replay preserves the database cutoff for its default snapshot only", async () => {
  const precise = "2026-12-05T13:00:00.123456Z";
  const recorded = [];
  const queries = load("lib/queries-asof.ts", {
    "./db": { sql: () => async (parts, ...values) => {
      assert.match(parts.join("?"), /TO_CHAR\(MAX\(ts\) AT TIME ZONE 'UTC'/);
      assert.deepEqual(values, ["tenant-a"]);
      return [{ earliest: new Date("2026-12-05T12:00:00Z"), latest_cutoff: precise }];
    } },
    "./schemas": {}, "./roles": {}, "./activity-renderer": {},
    "./tenant": { getTenantId: async () => "tenant-a" },
    "./queries": {}, "./runs": {}, "./roster": {}, "./team": {},
  });
  const range = await queries.activityTimeRange();
  assert.equal(range.latestCutoff, precise);
  assert.equal(range.latest, "2026-12-05T13:00:00.123Z");

  const capture = (name, value) => { recorded.push([name, value]); return []; };
  const replay = load("app/hq/replay/page.tsx", {
    "@/components/floor/Floor": {}, "@/components/river/River": {},
    "@/components/hero/HeroEvent": {}, "@/components/AmbientParticles": {},
    "@/components/replay/TimeScrubber": {},
    "react/jsx-runtime": { jsx: () => null, jsxs: () => null },
    "@/lib/queries-asof": {
      activityTimeRange: async () => range,
      listActiveAgentsAt: (at) => capture("crew", at),
      listRecentEventsAt: (at) => capture("activity", at),
      getHeroEventAt: (at) => capture("hero", at),
    },
  }).default;
  await replay({ searchParams: Promise.resolve({}) });
  assert.deepEqual(recorded.splice(0), [["crew", precise], ["activity", precise], ["hero", precise]]);
  await replay({ searchParams: Promise.resolve({ at: range.latest }) });
  assert.deepEqual(recorded, ["crew", "activity", "hero"].map((name) => [name, new Date(range.latest)]));
});
