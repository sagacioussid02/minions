/* eslint-disable @typescript-eslint/no-require-imports */
// RCA-2 (minions-hq-rca-2.md) read-path fixes R1, R4, R6, R7:
//  R1 — presence's "reviewing" tier defers to the reconciled pr_state, so a
//       PR merged outside the review loop no longer freezes its reviewer.
//  R4 — the Activity River shares the #415 recovery rule with Home: a job
//       failure a later run succeeded past renders as recovered history.
//  R6 — Jobs header counts come from one aggregate over the whole queue;
//       the list under them is labelled the recent window.
//  R7 — listActiveAgents derives its project set from tenant_projects
//       only; history rows alone no longer conjure project pods.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const json = (p) => ({ __esModule: true, default: require(p) });
const cron = load("lib/cron-schedule.ts", {
  "./time-format": load("lib/time-format.ts"),
  "../../src/minions/scheduled/ritual_schedules.json": json("../../src/minions/scheduled/ritual_schedules.json"),
  "../../src/minions/scheduled/workflow_schedules.json": json("../../src/minions/scheduled/workflow_schedules.json"),
});
const ep = load("lib/error-presentation.ts");
const q = load("lib/job-queries.ts", { "./cron-schedule": cron, "./error-presentation": ep });
const panel = load("components/crew/JobsPanel.tsx", {
  "@/lib/job-queries": q,
  "@/lib/error-presentation": ep,
});
const roles = load("lib/roles.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"),
  "./roles": roles,
  "./error-presentation": ep,
});

const queriesSrc = fs.readFileSync(path.join(__dirname, "..", "lib/queries.ts"), "utf8");
const agentsBody = queriesSrc.slice(
  queriesSrc.indexOf("export async function listActiveAgents"),
  queriesSrc.indexOf("function liveRunFromRow"),
);

// ---------- R1 ----------

test("R1: the reviewing join defers to the reconciled pr_state", () => {
  const reviewing = agentsBody.slice(agentsBody.indexOf(") reviewing ON TRUE") - 900, agentsBody.indexOf(") reviewing ON TRUE"));
  assert.match(reviewing, /review_status' IN/);
  assert.match(reviewing, /er\.pr_state IS NULL OR er\.pr_state = 'open'/,
    "a run whose PR sync has closed out (merged/closed/nonexistent) must not read as reviewing");
});

// ---------- R7 ----------

test("R7: presence synthesis is restricted to registered projects", () => {
  assert.match(agentsBody, /registered_projects AS \(/);
  assert.match(agentsBody, /SELECT project AS key FROM tenant_projects/);
  assert.match(agentsBody, /manifest_json->>'name' AS key/);
  const restrictions = agentsBody.match(/IN \(SELECT key FROM registered_projects\)/g) ?? [];
  assert.ok(restrictions.length >= 7, `expected the registry restriction on every history source, got ${restrictions.length}`);
});

test("R7: the pod scaffold reads tenant_projects only — no history union, founder included", () => {
  const scaffold = agentsBody.slice(agentsBody.indexOf("Scaffold the full configured roster"));
  assert.match(scaffold, /FROM tenant_projects WHERE tenant_id = \$\{tid\}/);
  assert.doesNotMatch(scaffold, /SELECT project FROM (decisions|activity_log|cost_log)/,
    "history tables must not re-enter the project set");
  assert.doesNotMatch(scaffold, /tenant\.founder\s*\?/, "the founder no longer gets a history-based branch");
  const mergeFilter = agentsBody.slice(agentsBody.indexOf("Surface any activity-derived agents"));
  assert.match(mergeFilter, /if \(r\.project && !projects\.includes\(r\.project\)\) continue;/);
});

// ---------- R4 ----------

const ev = (over = {}) => ({
  id: 1,
  ts: "2026-12-20T10:00:00.000Z",
  event: "job_dead",
  project: "demo-site",
  role: null,
  decision_id: null,
  decision_summary: null,
  crew: null,
  run_id: null,
  error: "pr_sync failed: Connection unexpectedly closed",
  payload: { kind: "pr_sync", attempt: 3, max_attempts: 3 },
  ...over,
});
const RECOVERED_AT = "2026-12-20T11:05:00.000Z";

test("R4: a recovered job failure renders as history in the River", () => {
  const line = renderer.describe(ev({ recovered_at: RECOVERED_AT }));
  assert.match(line, /FAILED/);
  assert.match(line, /recovered: a later run succeeded/);
  assert.equal(renderer.eventClass(ev({ recovered_at: RECOVERED_AT })), null,
    "a recovered failure is not an incident");
});

test("R4: an unrecovered job failure still renders as a failure", () => {
  const line = renderer.describe(ev());
  assert.match(line, /FAILED, out of retries/);
  assert.doesNotMatch(line, /recovered: a later run succeeded/);
  assert.equal(renderer.eventClass(ev()), "failure");
});

test("R4: a recovered retrying failure renders as history too", () => {
  const retrying = ev({ event: "job_retrying", payload: { kind: "pr_sync", attempt: 1, max_attempts: 3 }, recovered_at: RECOVERED_AT });
  assert.match(renderer.describe(retrying), /recovered: a later run succeeded/);
  assert.equal(renderer.eventClass(retrying), null);
});

test("R4: listRecentEvents computes recovered_at with the shared #415 rule", () => {
  const body = queriesSrc.slice(
    queriesSrc.indexOf("export async function listRecentEvents"),
    queriesSrc.indexOf("// ---------- Cost ----------"),
  );
  assert.match(body, /AS recovered_at/);
  assert.match(body, /al\.event IN \('job_dead', 'job_retrying'\)/);
  assert.match(body, /s\.kind = al\.payload->>'kind'/);
  assert.match(body, /s\.project IS NOT DISTINCT FROM al\.project/);
  assert.match(body, /s\.status = 'succeeded'/);
  assert.match(body, /s\.finished_at > al\.ts/);
  assert.match(body, /recovered_at: r\.recovered_at \? r\.recovered_at\.toISOString\(\) : null/);
});

// ---------- R6 ----------

test("R6: jobQueueCounts is one aggregate statement over the whole queue", async () => {
  const seen = [];
  const db = async (strings) => {
    seen.push(strings.join("?"));
    return [
      { key: "succeeded", n: 40 },
      { key: "dead", n: 2 },
      { key: "recovered", n: 5 },
      { key: "pending", n: 3 },
      { key: "retrying", n: 1 },
    ];
  };
  const counts = await q.jobQueueCounts(db, "00000000-0000-0000-0000-000000000000");
  assert.equal(seen.length, 1, "one statement = every count at the same instant");
  assert.match(seen[0], /WITH keyed AS/);
  assert.match(seen[0], /GROUP BY key/);
  assert.match(seen[0], /first_success/, "dead rows are keyed by the #266 recovery fact");
  assert.match(seen[0], /site_sentry/, "the population matches the list's (succeeded site checks out)");
  assert.equal(counts.all, 51);
  assert.equal(counts.succeeded, 40);
  assert.equal(counts.dead, 2, "the Failed count is current failures only");
  assert.equal(counts.recovered, 5);
  assert.equal(counts.pending, 3);
  assert.equal(counts.retrying, 1);
});

const NOW = new Date("2026-12-20T22:00:00Z");
function succeededJob(overrides = {}) {
  return {
    id: "s1", kind: "pr_sync", project: "demo-site", status: "succeeded",
    run_at: "2026-12-20T18:45:00.000Z", attempts: 1, max_attempts: 3, outcome: "synced: 0 changed",
    last_error: null, created_at: "2026-12-20T18:45:00.000Z", finished_at: "2026-12-20T18:45:00.000Z",
    pinned: false, recovered_at: null, ...overrides,
  };
}

test("R6: the panel header shows the queue counts, and the list says it holds active jobs and recent history", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, {
      jobs: [succeededJob()],
      now: NOW,
      counts: { all: 99, succeeded: 42, dead: 3 },
    }),
  );
  assert.match(html, /All 99/, "the header counts the whole queue, not the one-row window");
  assert.match(html, /Succeeded 42/);
  assert.match(html, /Failed 3/);
  // #607: the list holds every active job plus recent history, and says so.
  assert.match(html, />active \+ recent history</, "the list says what it holds");
});

test("R6: without queue counts the panel falls back to counting the list", () => {
  const html = renderToStaticMarkup(
    React.createElement(panel.JobsPanel, { jobs: [succeededJob()], now: NOW }),
  );
  assert.match(html, /All 1/);
  assert.match(html, /Succeeded 1/);
});

// #800: the Jobs total only moves when work happens. A routine site check is
// counted (and listed) only once it has failed, so one passing never takes
// a row out of All. Real SQL in PGlite, through the jobs lifecycle.
test("#800: Jobs All does not drop when a site check passes (PGlite)", async (t) => {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return;
  }
  const pg = new PGlite();
  await pg.exec(`CREATE TABLE jobs (
    id uuid PRIMARY KEY, tenant_id uuid, kind text, project text, status text,
    run_at timestamptz, attempts int, max_attempts int, outcome text, last_error text,
    created_at timestamptz, finished_at timestamptz, payload jsonb DEFAULT '{}', dedupe_key text)`);
  const T = "11111111-1111-1111-1111-111111111111";
  const db = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += "$" + i + strings[i];
    return (await pg.query(text, vals)).rows;
  };
  let n = 0;
  const add = async (kind, status) => {
    n += 1;
    const id = "00000000-0000-0000-0000-" + String(n).padStart(12, "0");
    const at = new Date(Date.UTC(2026, 11, 30, 8, n)).toISOString();
    await pg.query(
      "INSERT INTO jobs VALUES ($1, $2, $3, 'go-tally', $4, $5, 1, 3, NULL, NULL, $5, CASE WHEN $4 IN ('succeeded','dead') THEN $5::timestamptz END)",
      [id, T, kind, status, at],
    );
    return id;
  };
  const set = (id, status, error = null) =>
    pg.query(
      "UPDATE jobs SET status = $2, last_error = COALESCE($3, last_error), finished_at = CASE WHEN $2 IN ('succeeded','dead') THEN now() END WHERE id = $1",
      [id, status, error],
    );
  const all = async () => (await q.jobQueueCounts(db, T)).all;

  await add("scrum", "succeeded");
  await add("pr_sync", "pending");
  await add("site_sentry", "succeeded");
  const start = await all();
  assert.equal(start, 2, "the passed site check is not counted");

  const sentry = await add("site_sentry", "pending");
  assert.equal(await all(), start, "a site check in flight is not counted yet");
  await set(sentry, "running");
  assert.equal(await all(), start);
  await set(sentry, "succeeded");
  assert.equal(await all(), start, "the site check passed: All did not move");

  const flaky = await add("site_sentry", "pending");
  await set(flaky, "pending", "timeout");
  assert.equal(await all(), start + 1, "a site check that failed is counted");
  await set(flaky, "succeeded");
  assert.equal(await all(), start + 1, "and stays counted when its retry passes");

  const broken = await add("site_sentry", "pending");
  await set(broken, "dead", "site down");
  assert.equal(await all(), start + 2, "a dead site check is counted");

  // A deploy check is deploy work: counted and listed in every state (Dot r1).
  const deploy = await add("site_sentry", "pending");
  await pg.query("UPDATE jobs SET payload = $2, dedupe_key = $3 WHERE id = $1", [
    deploy, JSON.stringify({ sha: "abc123" }), "site_sentry_deploy:t:go-tally:abc123",
  ]);
  assert.equal(await all(), start + 3, "a pending deploy check is counted");
  await set(deploy, "succeeded");
  assert.equal(await all(), start + 3, "and stays counted when it passes");

  // A routine check whose job ran cleanly but found the site down is a
  // health result, not a job failure: left out here, as the label says.
  const down = await add("site_sentry", "pending");
  await pg.query("UPDATE jobs SET status = 'succeeded', outcome = '1 of 1 checks failing (/health: 503)' WHERE id = $1", [down]);
  assert.equal(await all(), start + 3);

  // The list never shows a row the count leaves out.
  const rows = await q.recentJobs(db, T);
  const ids = new Set(rows.map((r) => r.id));
  assert.equal(ids.has(sentry), false, "the clean site check is not listed");
  assert.equal(ids.has(down), false);
  assert.equal(ids.has(flaky), true);
  assert.equal(ids.has(broken), true);
  assert.equal(ids.has(deploy), true, "the deploy check is listed");
  await pg.close();
});

test("#800: the Jobs panel says what it leaves out, also when empty", () => {
  const html = renderToStaticMarkup(React.createElement(panel.JobsPanel, { jobs: [], counts: { all: 0 } }));
  assert.match(html, /Routine site checks are counted only when the check job fails; site health is on Sentry\./);
  assert.match(html, /No matching jobs yet\. Routine site checks are left out unless the check job itself failed\./);
  assert.doesNotMatch(html, /No jobs have run for this workspace yet/);
});
