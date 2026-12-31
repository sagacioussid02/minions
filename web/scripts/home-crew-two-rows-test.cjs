/* eslint-disable @typescript-eslint/no-require-imports */
// Home crew strip two-row window (owner direction, Dec 16, 2026): the
// crew at the top of Home shows two rows of chips by default, with a
// "Show all N crew" / "Show less" control that exists only when the
// crew genuinely overflows two rows. The window math is a pure function
// over the strip's measured chips-per-row; these tests pin the math and
// the component wiring (collapsed by default, toggle gated on overflow).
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
const lively = load("lib/lively-home.ts", { "./failure-events": load("lib/failure-events.ts"), "./sentry": sentry, "./schemas": schemas, "./decisions-inbox": decisionsInbox });

// The lib loads through a vm realm, so its result objects carry that
// realm's prototype — compare the window field by field, not deepEqual.
function assertWindow(actual, visible, hidden, overflows) {
  assert.equal(actual.visible, visible);
  assert.equal(actual.hidden, hidden);
  assert.equal(actual.overflows, overflows);
}

const stripSource = fs.readFileSync(
  path.join(__dirname, "../components/home/PresenceStrip.tsx"),
  "utf8",
);

test("collapsed window is exactly two rows of the measured row size", () => {
  assert.equal(lively.CREW_STRIP_COLLAPSED_ROWS, 2);
  // Wide desktop: 5 chips per row -> 10 visible, the rest behind expand.
  assertWindow(lively.crewStripWindow(30, 5, false), 10, 20, true);
  // Narrow phone: 1 chip per row -> 2 visible.
  assertWindow(lively.crewStripWindow(5, 1, false), 2, 3, true);
  // Tablet: 3 per row -> 6 visible.
  assertWindow(lively.crewStripWindow(7, 3, false), 6, 1, true);
});

test("expanded shows everyone and still reports the overflow", () => {
  assertWindow(lively.crewStripWindow(30, 5, true), 30, 0, true);
});

test("a crew that fits two rows never overflows — no control, no gap", () => {
  // Exactly two full rows.
  assertWindow(lively.crewStripWindow(10, 5, false), 10, 0, false);
  // Fewer than two rows.
  assertWindow(lively.crewStripWindow(8, 5, false), 8, 0, false);
  assertWindow(lively.crewStripWindow(1, 5, false), 1, 0, false);
  assertWindow(lively.crewStripWindow(0, 5, false), 0, 0, false);
});

test("before measurement (server render) the window is the whole list", () => {
  assertWindow(lively.crewStripWindow(30, null, false), 30, 0, false);
  assertWindow(lively.crewStripWindow(30, 0, false), 30, 0, false);
});

test("the strip wires the window: collapsed default, toggle only on overflow", () => {
  // The component computes its window from the measured per-row count.
  assert.ok(
    stripSource.includes("crewStripWindow(shown.length, perRow, expanded)"),
    "PresenceStrip must derive its window from crewStripWindow",
  );
  // Collapsed on every fresh load: the expanded state starts false.
  assert.ok(
    stripSource.includes("const [expanded, setExpanded] = useState(false)"),
    "the strip must start collapsed",
  );
  // Overflow chips are hidden whole (display:none), never clipped.
  assert.ok(stripSource.includes("data-presence-chip"));
  assert.ok(stripSource.includes('display: "none"'));
  // The control renders only when the window overflows, in the site's
  // voice, and mirrors its state to aria-expanded.
  assert.ok(stripSource.includes("win.overflows &&"));
  // Deliberate (Claude HOLD on #797): the label reads the shared
  // crewCounts, not the folded chip count — expanded it names the
  // directory total, collapsed the acted count, so the button agrees
  // with the Roster's "acted of total" instead of counting chips.
  assert.ok(
    stripSource.includes("`Show all ${everyone ? counts.total : counts.acted} crew`"),
  );
  assert.ok(stripSource.includes('"Show less"'));
  assert.ok(stripSource.includes("aria-expanded={expanded}"));
  // Chips keep their identity and destination: same roster link per agent.
  assert.ok(
    stripSource.includes("href={`/hq/roster/${encodeURIComponent(e.agentId)}`}"),
    "chip links must be unchanged",
  );
});
