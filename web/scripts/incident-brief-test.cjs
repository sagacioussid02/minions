process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// An incident card has to say what broke, when, what it hit, who has it and
// whether the owner has to act. The raw provider error is not an answer.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(__dirname, "..", file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, Date, Number, String, require: (n) => imports[n] });
  return exports;
}

const timeFormat = load("lib/time-format.ts");
const { incidentBrief } = load("lib/incident-brief.ts", {
  "./time-format": timeFormat,
  "./error-presentation": load("lib/error-presentation.ts"),
});

const facts = (over) => ({
  summary: "details in incident x",
  sample: "BadRequestError: Your credit balance is too low (request_id: abc)",
  severity: "high",
  status: "open",
  resolution: null,
  regression: false,
  firstSeen: new Date("2026-12-11T18:00:00Z"),
  lastSeen: new Date("2026-12-11T23:00:00Z"),
  resolvedAt: null,
  occurrences: 3,
  projects: "demo-site",
  kinds: "execute_approved,weekly_planning",
  diagnosisState: null,
  cause: null,
  fixState: null,
  fixPr: null,
  ...over,
});

test("an open credit outage is the owner's, in plain words", () => {
  const b = incidentBrief(facts({}));
  assert.equal(b.title, "The AI provider ran out of credits");
  assert.equal(b.needsYou, true);
  assert.equal(b.owner, "You");
  assert.match(b.next, /Add credits/);
  assert.equal(b.affected, "Engineer runs, sprint planning on demo-site");
  assert.equal(b.when, "Dec 11, 11:00 AM MST to Dec 11, 4:00 PM MST, failed 3 times");
});

test("one that stopped on its own asks for nothing and says how to prevent it", () => {
  const b = incidentBrief(facts({ status: "resolved", resolution: "stopped_occurring", occurrences: 1 }));
  assert.equal(b.state, "Stopped on its own");
  assert.equal(b.needsYou, false);
  assert.match(b.next, /Nothing was changed.*auto-reload/);
  assert.match(b.when, /failed once$/);
});

test("a waiting fix is an approval; a running one is the crew's", () => {
  const waiting = incidentBrief(facts({ fixState: "proposed" }));
  assert.equal(waiting.needsYou, true);
  assert.equal(waiting.action.href, "/hq/decisions");
  const running = incidentBrief(facts({ fixState: "running" }));
  assert.equal(running.needsYou, false);
  assert.equal(running.owner, "The crew");
});

test("an untriaged unknown failure says nobody has it yet", () => {
  const b = incidentBrief(facts({ sample: "KeyError: 'sprint'" }));
  assert.equal(b.owner, "Nobody yet");
  assert.equal(b.title, "KeyError: 'sprint'");
});
