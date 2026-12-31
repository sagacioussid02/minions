/* eslint-disable @typescript-eslint/no-require-imports */
// #803: exercise the actual reader, card, detail transcript and live stream.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  const stub = new Proxy({}, { get: () => () => ({}) });
  vm.runInNewContext(code, {
    exports, Date, console, process: { env: {} }, ...globals,
    require: (name) => name in imports ? imports[name]
      : name.startsWith(".") || name.startsWith("@/") ? stub : require(name),
  });
  return exports;
}
const format = load("lib/meetings/format.ts");
const rituals = load("lib/meetings/rituals.ts");
const goal = "Improve checkout reliability";
const otherGoal = "Document release procedure";
// The goal is beyond the old 280-character cutoff.
const raw = JSON.stringify({internal_trace: "NOT-A-PREVIEW-" + "x".repeat(500), goal,
  features: [{title: "Retry correctly", description: "Retain original order state"}]});
const fenced = "```json\n" + JSON.stringify({goal: otherGoal, metadata: "NOT-A-PREVIEW"}) + "\n```";
const incomplete = '{"goal":"Never guess this incomplete val';
const plain = "**Discussed** deployment\n- Next step";
const now = new Date("2026-12-30T11:00:00Z");
const tenant = "tenant-a";
const payload = (content, n = 1, role = "product_owner") => ({
  run_id: "r1", crew: "planning", project: "demo", sequence: n,
  agent_role: role, role_in_conversation: "synthesis", content,
  created_at: now.toISOString(), agent_display_name: "Planner",
});
const turnRows = [payload(fenced, 1, "manager"), payload(raw, 2)];
const life = {started_at: now, last_event_at: now, finished_ok: true, failed: false, decision_id: null};
function readFixture() {
  const db = async (strings, ...values) => {
    const sql = strings.join("?");
    if (sql.includes("to_regclass")) return [{ok: true}];
    assert.ok(values.includes(tenant), "reads remain tenant scoped");
    if (sql.includes("WITH run_window")) return [{run_id: "r1", crew: "planning", project: "demo", turn_count: 2, ...life}];
    if (sql.includes("DISTINCT ON (run_id, agent_role)"))
      return turnRows.map(p => ({run_id: "r1", agent_role: p.agent_role, payload: p}));
    if (sql.includes("DISTINCT ON (run_id)")) return [{run_id: "r1", payload: turnRows[1]}];
    if (sql.includes("SELECT payload")) return turnRows.map(p => ({payload: p}));
    if (sql.includes("FROM activity_log")) return [life];
    assert.fail("Unexpected fixture SQL: " + sql);
  };
  return load("lib/queries.ts", {"./db": {sql: () => db}, "./tenant": {getTenantId: async () => tenant},
    "./meetings/format": format, "./meetings/rituals": rituals});
}
const roundTable = load("components/meetings/RoundTable.tsx", {
  "@/components/Avatar": {Avatar: () => null}, "@/lib/meetings/rituals": rituals,
  "@/lib/meetings/format": format, "@/lib/roles": {roleShortLabel: role => role},
});
const localTime = {LocalTime: ({iso}) => React.createElement("time", {dateTime: iso})};
const list = load("components/meetings/MeetingsList.tsx", {
  "next/link": {__esModule: true, default: p => React.createElement("a", {href: p.href}, p.children)},
  "@/lib/meetings/format": format, "@/components/time/LocalTime": localTime, "./RoundTable": roundTable,
});
const noPayload = html => assert.doesNotMatch(html, /NOT-A-PREVIEW|&quot;goal&quot;/);

test("valid, fenced, malformed and legacy previews retain raw content but never guess", () => {
  for (const [input, expected] of [[raw, goal], [fenced, otherGoal], ["Here is the plan:\n" + raw, goal],
    ['[{"title":"Track work"}]', "Track work"],
    ["```\n{\"summary\":\"Plain fence\"}\n```", "Plain fence"]]) {
    const result = format.humanize(input);
    assert.equal(result.preview, expected);
    assert.equal(result.body, input);
    assert.equal(result.isJson, true);
  }
  for (const input of [incomplete, raw.slice(0, 280) + "…", '{"internal_trace":"NOT-A-PREVIEW"}',
    "```json\n" + incomplete, '[{"title":"partial']) {
    const result = format.humanize(input);
    assert.equal(result.isJson, true);
    assert.match(result.preview, /Structured output/);
    assert.equal(result.body, input);
    assert.doesNotMatch(result.preview, /NOT-A-PREVIEW|\{|Never guess/);
  }
  for (const input of [plain, "[Planning] needs feedback", "[Read guide](https://example.test)",
    "[123](https://example.test)", "[2026-12-30] Planning"]) assert.equal(format.humanize(input).isJson, false);
  assert.equal(format.humanize(plain).preview, "Discussed deployment Next step");
});

test("actual list/detail reader plus SSR card and table preserve goal past the old cutoff", async () => {
  const q = readFixture();
  const rows = await q.listMeetings();
  assert.equal(rows.length, 1);
  assert.equal(rows[0].latest_turn.content_preview, goal);
  assert.equal(rows[0].latest_turn.content_full, raw);
  assert.equal(rows[0].seats.find(s => s.agent_role === "manager").last_turn_preview, otherGoal);
  const detail = await q.getMeeting("r1");
  assert.equal(detail.turns[0].content_preview, otherGoal);
  assert.equal(detail.turns[0].content_full, fenced);
  assert.equal(detail.turns[1].content_preview, goal);
  assert.equal(detail.turns[1].content_full, raw);
  const html = renderToStaticMarkup(React.createElement(list.MeetingsList, {meetings: rows}));
  assert.match(html, /Improve checkout reliability/); noPayload(html);
  const table = renderToStaticMarkup(React.createElement(roundTable.RoundTable, {seats: detail.seats, multiAgent: true}));
  assert.match(table, /Improve checkout reliability/);
  assert.match(table, /Document release procedure/); noPayload(table);
  // The visible card also handles old cached/server previews.
  const legacy = {...rows[0], latest_turn: {...rows[0].latest_turn, content_preview: raw.slice(0, 280) + "…"}};
  const legacyHtml = renderToStaticMarkup(React.createElement(list.MeetingsList, {meetings: [legacy]}));
  assert.match(legacyHtml, /Improve checkout reliability/); noPayload(legacyHtml);
  const onlyIncomplete = {...legacy, latest_turn: {...legacy.latest_turn, content_full: "", content_preview: incomplete}};
  const badHtml = renderToStaticMarkup(React.createElement(list.MeetingsList, {meetings: [onlyIncomplete]}));
  assert.match(badHtml, /Structured output/);
  assert.doesNotMatch(badHtml, /Never guess|&quot;goal&quot;/);
});

test("actual live stream uses the same humanized preview and preserves the turn", async () => {
  const detail = await readFixture().getMeeting("r1");
  const controller = new AbortController();
  let pollCount = 0;
  const db = async (strings, ...values) => {
    assert.match(strings.join("?"), /tenant_id/); assert.ok(values.includes(tenant));
    return pollCount++ === 0 ? [{payload: payload(raw, 3)}] : [];
  };
  const route = load("app/api/meetings/[run_id]/stream/route.ts", {
    "@/lib/db": {sql: () => db}, "@/lib/queries": {getMeeting: async () => detail},
    "@/lib/tenant": {getTenantId: async () => tenant}, "@/lib/meetings/format": format,
    "@/lib/schemas": {MeetingDetailSchema: {parse: x => x}, MeetingTurnSchema: {parse: x => x}},
  }, {TextEncoder, Response, ReadableStream, setTimeout: fn => setTimeout(fn, 0)});
  const response = await route.GET(new Request("https://example.test", {signal: controller.signal}),
    {params: Promise.resolve({run_id: "r1"})});
  const reader = response.body.getReader();
  try {
    assert.match(new TextDecoder().decode((await reader.read()).value), /^event: init/);
    const message = new TextDecoder().decode((await reader.read()).value);
    assert.match(message, /^event: turn/);
    const turn = JSON.parse(message.match(/^data: (.*)$/m)[1]);
    assert.equal(turn.content_preview, goal);
    assert.equal(turn.content_full, raw);
  } finally {controller.abort(); await reader.cancel();}
});

test("feed handles an existing and new seat from legacy full turns", async () => {
  const initial = await readFixture().getMeeting("r1");
  let reducer, state;
  const feed = load("lib/meetings/use-meeting-feed.ts", {
    "./format": format,
    react: {useMemo: fn => fn(), useCallback: fn => fn, useEffect: () => {},
      useRef: current => ({current}), useState: initial => [initial, () => {}],
      useReducer: (fn, arg, init) => {reducer = fn; state = init(arg); return [state, () => {}];}},
  });
  feed.useMeetingFeed(initial);
  const legacy = {...initial.latest_turn, content_preview: raw.slice(0, 200) + "…"};
  state = reducer(state, {kind: "turn", turn: legacy});
  assert.equal(state.meeting.seats.find(s => s.agent_role === "product_owner").last_turn_preview, goal);
  state = reducer(state, {kind: "turn", turn: {...legacy, agent_role: "qa", sequence: 3}});
  assert.equal(state.meeting.seats.find(s => s.agent_role === "qa").last_turn_preview, goal);
});

test("2D transcript presents the headline initially; raw is explicit expansion only", async () => {
  const initial = await readFixture().getMeeting("r1");
  const renderMeeting = expanded => {
    const view = load("components/meetings/LiveMeeting.tsx", {
      react: {useMemo: fn => fn(), useState: () => [expanded, () => {}]},
      "@/lib/meetings/format": format, "@/lib/meetings/prose": load("lib/meetings/prose.tsx"),
      "@/lib/roles": {agentLabel: (name, role) => name || role},
      "@/lib/meetings/use-meeting-feed": {useMeetingFeed: () => ({meeting: initial, isLive: true,
        lastRevealedSequence: 2, transportLabel: "live", lastHeartbeatAt: 0, transportError: false})},
      "./RoundTable": roundTable, "@/components/time/LocalTime": localTime,
    });
    return renderToStaticMarkup(React.createElement(view.LiveMeeting, {initial}));
  };
  const hidden = renderMeeting(false);
  assert.match(hidden, /show raw JSON/);
  assert.match(hidden, /Improve checkout reliability/); noPayload(hidden);
  const shown = renderMeeting(true);
  assert.match(shown, /<pre/);
  assert.match(shown, /NOT-A-PREVIEW/);
  assert.match(shown, /&quot;goal&quot;/);
  assert.match(shown, /collapse/);
});
