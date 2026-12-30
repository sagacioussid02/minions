/* eslint-disable @typescript-eslint/no-require-imports */
// #792: Founder HQ's Home said "of $5 weekly budget" while /api/cost for the
// same tenant returned week_cap_usd 4.5 and computed fraction_of_week_cap
// against 4.5. The sidebar gauge rounded the cap to whole dollars. These
// tests render the actual gauge (SSR) from one cost summary and require the
// cap it prints to be the API's own number, in the shared money format.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const WEB = path.join(__dirname, "..");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(WEB, file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, module: { exports }, process, Number, Map, Set, Date, JSON, Math, Error, Promise, URL, Object, Array, String,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const unattributed = load("lib/unattributed.ts");
const Link = ({ href, children, ...rest }) => React.createElement("a", { href, ...rest }, children);
function sidebar(state) {
  return load("components/sidebar/Sidebar.tsx", {
    "next/link": { __esModule: true, default: Link },
    "@/components/time/LocalTime": { LocalTime: ({ iso }) => iso },
    "@/lib/unattributed": unattributed,
    "@tanstack/react-query": { useQuery: ({ initialData }) => ({ data: initialData, isError: false }) },
    "@/lib/sentry": { siteCounts: () => ({}), siteTile: () => ({}) },
    "@/lib/cost-gauge": { costGaugeState: () => state },
    "@/lib/cost-client": { costQueryKey: (s) => ["cost", s], costScope: () => "unscoped", fetchCostFor: async () => ({}) },
    "@/components/crew/GuidancePanel": { GuidancePanel: () => null },
  });
}
const text = (el) => renderToStaticMarkup(el).replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ");

// The founder's /api/cost on Dec 29: $2.23 this week against a $4.50 cap.
const FOUNDER = {
  today_usd: 0.4,
  week_to_date_usd: 2.23,
  lifetime_usd: 30,
  week_cap_usd: 4.5,
  fraction_of_week_cap: 2.23 / 4.5,
  sandbox_limits: [],
  unattributed_usd: 0,
  ledger: { status: "ok", source_at: "2026-12-29T23:00:00Z", effective_rows: 12 },
  provenance: null,
};

test("the gauge prints the API's own weekly budget, never a rounded one", () => {
  const out = text(React.createElement(sidebar("has_data").CostGauge, { summary: FOUNDER, stale: false }));
  assert.match(out, /of \$4\.50 weekly budget/);
  assert.doesNotMatch(out, /\$5 weekly budget/);
  assert.match(out, /\$2\.23/);
});

test("a week with no spend states the same budget", () => {
  const zero = { ...FOUNDER, week_to_date_usd: 0, fraction_of_week_cap: 0 };
  const out = text(React.createElement(sidebar("zero_week").CostGauge, { summary: zero, stale: false }));
  assert.match(out, /Weekly budget \$4\.50\./);
});

test("a whole-dollar budget still reads in the one money format", () => {
  const out = text(React.createElement(sidebar("has_data").CostGauge, {
    summary: { ...FOUNDER, week_cap_usd: 25, fraction_of_week_cap: 2.23 / 25 },
    stale: false,
  }));
  assert.match(out, /of \$25\.00 weekly budget/);
});

test("no surface rounds the weekly budget apart from the API's number", () => {
  for (const file of ["components/sidebar/Sidebar.tsx"]) {
    const src = fs.readFileSync(path.join(WEB, file), "utf8");
    assert.doesNotMatch(src, /week_cap_usd\.toFixed\(/);
  }
});
