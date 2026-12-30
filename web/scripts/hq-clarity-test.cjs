/* eslint-disable @typescript-eslint/no-require-imports */
// HQ triage (Dec 2026): an incident row says what broke and links to it, the
// hero never presents a months-old event as news, and every "Right now"
// count opens the list it counts.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const root = path.join(__dirname, "..");
const read = (f) => fs.readFileSync(path.join(root, f), "utf8");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, Date, Number, String, JSON, console, process: { env: {} },
    require: (name) => {
      if (name === "./runs" && !(name in imports) && imports["./db"]) return load("lib/runs.ts", { "./db": imports["./db"] });
      return name in imports ? imports[name] : require(name);
    },
  });
  return exports;
}

const roles = load("lib/roles.ts");
const team = load("lib/team.ts", { "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") } });
const ep = load("lib/error-presentation.ts");
const renderer = load("lib/activity-renderer.ts", { "./failure-events": load("lib/failure-events.ts"), "./roles": roles, "./error-presentation": ep });
const INCIDENT = "214ee6c2-0016-4289-b045-64359ffb37b4";

function incidentEvent(payload) {
  return {
    id: 1, ts: "2026-12-10T23:02:28Z", event: "incident_opened", project: "", role: null,
    decision_id: null, crew: "incidents", run_id: `incident-${INCIDENT}`, error: null,
    payload: { incident_id: INCIDENT, severity: "high", tenants: 1, ...payload },
  };
}

test("a pointer summary shows the private detail in the operator's feed", () => {
  const e = incidentEvent({
    summary: `details in incident ${INCIDENT}`,
    detail: "all LLM providers exhausted: anthropic: credit balance is too low",
  });
  const s = renderer.describe(e);
  assert.equal(s, "INCIDENT (HIGH): The AI provider ran out of credits");
  assert.doesNotMatch(s, /details in incident/);
});

test("a readable summary is shown as before", () => {
  const s = renderer.describe(incidentEvent({ summary: "project <name> not found", detail: null }));
  assert.equal(s, "INCIDENT (HIGH): project <name> not found");
});

test("incident rows link to the incident on the ops page", () => {
  const links = renderer.deepLinks(incidentEvent({ summary: "x" }));
  assert.deepEqual(JSON.parse(JSON.stringify(links)), [
    { label: "incident", href: `/admin/incidents#incident-${INCIDENT}` },
  ]);
  assert.match(read("app/admin/incidents/page.tsx"), /id=\{`incident-\$\{i\.id\}`\}/);
});

test("the ops page reads the sample error, the diagnosis and the fix", async () => {
  const ops = load("lib/ops-health.ts");
  const db = async (strings) => {
    const q = strings.join("?");
    if (q.includes("FROM ops_heartbeats")) return [];
    if (q.includes("FROM jobs")) return [{ count: 0, oldest: null }];
    assert.match(q, /LEFT JOIN incident_diagnoses/);
    assert.match(q, /LEFT JOIN incident_fixes/);
    return [{
      id: INCIDENT, summary: `details in incident ${INCIDENT}`, severity: "high", status: "open",
      regression: false, first_seen: new Date("2026-12-10T23:02:27Z"), last_seen: new Date("2026-12-10T23:02:27Z"),
      occurrences: 1, resolution: null, tenants: 1,
      sample: "all LLM providers exhausted", projects: "demo-site",
      diagnosis_state: "failed", cause: null, proposed_fix: null, diagnosis_error: "LLMProvidersExhaustedError",
      fix_state: null, fix_pr: null,
    }];
  };
  const h = await ops.readOpsHealth(db, new Date("2026-12-11T00:00:00Z"));
  const i = h.incidents[0];
  assert.equal(i.sample, "all LLM providers exhausted");
  assert.equal(i.projects, "demo-site");
  assert.deepEqual(JSON.parse(JSON.stringify(i.diagnosis)), {
    state: "failed", cause: null, fix: null, error: "LLMProvidersExhaustedError",
  });
  assert.equal(i.fixState, null);
  assert.equal(i.fixPr, null);
});

test("the hero looks back a week at most, and counts incidents and failures as news", () => {
  const q = read("lib/queries.ts");
  const hero = q.slice(q.indexOf("export async function getHeroEvent"), q.indexOf("export async function getHeroEvent") + 1600);
  assert.equal((hero.match(/make_interval\(days => \$\{HERO_WINDOW_DAYS\}\)/g) ?? []).length, 2);
  const list = q.slice(q.indexOf("const MEANINGFUL_EVENTS"), q.indexOf("];", q.indexOf("const MEANINGFUL_EVENTS")));
  for (const ev of ["incident_opened", "crew_failed", "scrum_created"]) assert.ok(list.includes(`"${ev}"`), ev);
});

test("every Right-now count links to a page that exists", () => {
  const side = read("components/sidebar/Sidebar.tsx");
  const items = [...side.matchAll(/\["([^"]+)", c\.\w+, "([^"]+)"\]/g)];
  assert.equal(items.length, 4);
  for (const [, label, href] of items) {
    const route = href.split("#")[0].split("/").filter(Boolean).join("/");
    assert.ok(fs.existsSync(path.join(root, "app", route, "page.tsx")), `${label} -> ${href}`);
  }
  assert.ok(items.some(([, label, href]) => label === "Open PRs" && href === "/hq/prs"));
  assert.match(read("components/home/NeedsYouStrip.tsx"), /id="needs-you"/);
});

test("the open-PR list is the same set the counter counts, with what blocks each", async () => {
  const tenant = { getTenantId: async () => "tenant-a", getCurrentTenant: async () => ({ tenant_id: "tenant-a", founder: true }) };
  const sql = async (strings, ...values) => {
    const q = strings.join("?");
    // #534: the open-PR set is two projections of GitHub's lifecycle —
    // engineer runs and dossier drafts. This fixture has no dossier PR.
    assert.match(q, /FROM dossier_drafts/);
    assert.match(q, /er\.pr_state = 'open'/);
    assert.ok(values.includes("tenant-a"));
    return [{
      project: "demo-site", pr_url: "https://github.com/acme-labs/demo-site/pull/121",
      completed_at: new Date("2026-12-02T12:39:39Z"),
      payload: { branch_name: "minions/eng/x", review_status: "changes_requested", ci_conclusion: "failure", merge_blocked_reason: "CI failing", last_synced_at: "2026-12-10T12:05:00Z", pr_title: "Add guided onboarding" },
      decision_summary: "Add guided onboarding",
      project_repo: "acme-labs/demo-site",
      kind: "implementation", pr_state: "open", candidate: true, decision_id: null, decision_status: null, dossier_blocked: null,
    }];
  };
  const queries = load("lib/queries.ts", {
    "./db": { sql: () => sql }, "./tenant": tenant, "./roles": roles,
    "./incident-brief": load("lib/incident-brief.ts", { "./error-presentation": load("lib/error-presentation.ts"), "./time-format": load("lib/time-format.ts") }), "./pr-verification": load("lib/pr-verification.ts"),
    "./activity-renderer": renderer, "./error-presentation": ep, "./card-plan": load("lib/card-plan.ts"), "./roster": load("lib/roster.ts", { "./team": team }), "./agent-activity": load("lib/agent-activity.ts"), "./agent-work": load("lib/agent-work.ts"),
    "./schemas": {}, "./meetings/rituals": {}, "./meetings/format": {}, "./sentry": load("lib/sentry.ts"),
    "./settings": load("lib/settings.ts"), "./team": team,
  });
  const [pr] = JSON.parse(JSON.stringify(await queries.listOpenPrs()));
  assert.deepEqual(pr, {
    project: "demo-site", prUrl: "https://github.com/acme-labs/demo-site/pull/121", prNumber: 121,
    // PR 5 task 1: the title is the PR's own, from sync's pr_title — the
    // decision_summary ("Add guided onboarding" here too) is no longer a
    // title source.
    title: "Add guided onboarding", branch: "minions/eng/x", openedAt: "2026-12-02T12:39:39.000Z",
    reviewStatus: "changes_requested", ci: "failure", blockedReason: "CI failing",
    unverifiedReason: null,
    // PR 5 task 1: sync evidence rides along — confirmed by the sync
    // stamp, stale against the freshness bound, no GitHub review/check
    // state captured on this row.
    syncError: null, lastSyncedAt: "2026-12-10T12:05:00Z", syncConfirmed: true, syncStale: true, freshReviewEvidence: false,
    githubReview: null, githubChecks: null,
    // #534: an engineer PR is an implementation PR with no owner-approval fact.
    kind: "implementation", approvalState: null, decisionId: null,
  });
});
