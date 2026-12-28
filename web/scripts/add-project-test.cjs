/* eslint-disable @typescript-eslint/no-require-imports */
// Add a project (#390): a tenant with a finished onboarding can connect a
// second repository from HQ. These tests pin the safety properties, not
// the pixels:
//   - the manifest write is gated by validation — a bad entry cannot be
//     written (the #269 silent-drop starts with a bad write);
//   - a repo is connectable only when the tenant's GitHub App installation
//     can actually access it (verified server-side, never the client's
//     word, never a tenant-supplied token);
//   - the new project starts with autonomy OFF whatever the tenant's
//     other projects have;
//   - adding a project never mutates the existing projects' state.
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
    crypto: globalThis.crypto,
    console,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

// A recording stand-in for lib/db's sql(): any call is a database write
// attempt, and tests assert on how many happened.
const dbCalls = [];
const recordingSql = async (strings, ...values) => {
  dbCalls.push({ strings, values });
  return [];
};
const tp = load("lib/tenant-projects.ts", { "./db": { sql: () => recordingSql }, "./writer-stamp": { writerStamp: () => ({ writer_fleet: "web", writer_commit: "test-commit", writer_db: "test-endpoint/test-db" }) }, });

const goodManifest = () =>
  tp.buildManifest({
    name: "ledgerline",
    description: "A tiny ledger library.",
    repoFullName: "minionsy/ledgerline",
    defaultBranch: "main",
    weeklyBudgetUsd: 25,
    monthlyBudgetUsd: 100,
    owner: "owner@example.com",
  });

// --- validateManifestShape -------------------------------------------------

test("a buildManifest manifest passes validation", () => {
  assert.equal(tp.validateManifestShape(goodManifest()), null);
});

test("validation rejects manifests the Python model would drop or that are unusable", () => {
  const cases = {
    "missing owner": (m) => delete m.owner,
    "empty owner": (m) => (m.owner = "  "),
    "empty name": (m) => (m.name = ""),
    "non-string description": (m) => (m.description = 42),
    "missing source": (m) => delete m.source,
    "non-github source": (m) => (m.source.kind = "gitlab"),
    "repo without owner/": (m) => (m.source.repo = "ledgerline"),
    "empty default branch": (m) => (m.source.default_branch = ""),
    "zero weekly budget": (m) => (m.weekly_budget_usd = 0),
    "negative monthly budget": (m) => (m.monthly_budget_usd = -5),
    "string budget": (m) => (m.weekly_budget_usd = "25"),
    "cadence below range": (m) => (m.planning_cadence_hours = 0),
    "cadence above range": (m) => (m.scrum_cadence_hours = 721),
    "fractional cadence": (m) => (m.planning_cadence_hours = 1.5),
    "negative sandbox cap": (m) => (m.sandbox_budget_usd = -1),
  };
  for (const [label, spoil] of Object.entries(cases)) {
    const m = goodManifest();
    spoil(m);
    assert.notEqual(tp.validateManifestShape(m), null, label);
  }
});

// --- createProjectValidated: the write gate --------------------------------

test("an invalid manifest is refused BEFORE any database write", async () => {
  dbCalls.length = 0;
  const bad = goodManifest();
  delete bad.owner;
  await assert.rejects(
    () => tp.createProjectValidated("tenant-1", "ledgerline", bad),
    tp.ManifestValidationError,
  );
  assert.equal(dbCalls.length, 0);
});

test("a valid manifest goes through to the write", async () => {
  dbCalls.length = 0;
  await tp.createProjectValidated("tenant-1", "ledgerline", goodManifest());
  assert.equal(dbCalls.length, 1);
});

// --- planAddProject ----------------------------------------------------------

const INSTALLATION_REPOS = [
  { full_name: "minionsy/hello-minions", default_branch: "main" },
  { full_name: "minionsy/ledgerline", default_branch: "develop" },
  { full_name: "minionsy/ts-tally", default_branch: "main" },
];
const HELLO = {
  project: "hello-minions",
  name: "hello-minions",
  repo: "minionsy/hello-minions",
  weeklyBudgetUsd: 40,
  monthlyBudgetUsd: 150,
};

function plan(overrides = {}) {
  return tp.planAddProject({
    plan: "starter",
    projectCap: 3,
    connections: [HELLO],
    installationRepos: INSTALLATION_REPOS,
    repoFullName: "minionsy/ledgerline",
    owner: "owner@example.com",
    ...overrides,
  });
}

test("a repo outside the installation cannot be connected", () => {
  const r = plan({ repoFullName: "someone-else/secret" });
  assert.equal(r.ok, false);
  assert.equal(r.error, "repo_not_in_installation");
});

test("an already-connected repo is refused", () => {
  const r = plan({ repoFullName: "minionsy/hello-minions" });
  assert.equal(r.ok, false);
  assert.equal(r.error, "already_connected");
});

test("the project cap is enforced", () => {
  const r = plan({ projectCap: 1 });
  assert.equal(r.ok, false);
  assert.equal(r.error, "project_cap_reached");
});

test("a connectable repo plans a valid manifest on the installation's facts", () => {
  const r = plan({ name: "Ledgerline", goal: "Track IOUs", pocMeans: "A CLI demo" });
  assert.equal(r.ok, true);
  assert.equal(r.slug, "ledgerline");
  assert.equal(r.manifest.source.repo, "minionsy/ledgerline");
  // The branch comes from GitHub's record of the installation repo,
  // never from anything the client sent.
  assert.equal(r.manifest.source.default_branch, "develop");
  assert.equal(tp.validateManifestShape(r.manifest), null);
  assert.equal(r.manifest.launch_brief.goal, "Track IOUs");
  assert.equal(r.manifest.launch_brief.poc_means, "A CLI demo");
});

test("the new project starts with autonomy OFF", () => {
  const r = plan({});
  assert.equal(r.ok, true);
  for (const key of [
    "autonomy_consented_at",
    "autonomy_expires_at",
    "autonomy_paused",
    "autonomy_frozen_at",
  ]) {
    assert.equal(key in r.manifest, false, key);
  }
  assert.equal(r.manifest.initiative.default_yes_enabled, false);
});

test("budgets are inherited from the tenant's first project, else the defaults", () => {
  const inherited = plan({});
  assert.equal(inherited.manifest.weekly_budget_usd, 40);
  assert.equal(inherited.manifest.monthly_budget_usd, 150);
  const fresh = plan({ connections: [] });
  assert.equal(fresh.ok, true);
  assert.equal(fresh.manifest.weekly_budget_usd, 25);
  assert.equal(fresh.manifest.monthly_budget_usd, 100);
});

test("the free plan's sandbox lifetime cap matches onboarding; paid plans get none", () => {
  const free = plan({ plan: "free", projectCap: 2 });
  assert.equal(free.manifest.sandbox_budget_usd, tp.SANDBOX_LIFETIME_BUDGET_USD);
  const paid = plan({});
  assert.equal("sandbox_budget_usd" in paid.manifest, false);
});

test("a free tester's project gets a $5 lifetime cap, from one shared constant", () => {
  assert.equal(tp.SANDBOX_LIFETIME_BUDGET_USD, 5);
  // Onboarding Step B must use the shared value, not a copy of its own.
  const route = fs.readFileSync(
    path.join(__dirname, "..", "app/api/onboard/projects/route.ts"),
    "utf8",
  );
  assert.doesNotMatch(route, /const SANDBOX_LIFETIME_BUDGET_USD\s*=/);
  assert.match(route, /SANDBOX_LIFETIME_BUDGET_USD,\s*\n[^}]*\} from "@\/lib\/tenant-projects"/);
});

test("a slug collision with a different repo suffixes instead of clobbering", () => {
  const other = { ...HELLO, project: "ledgerline", repo: "minionsy/other" };
  const r = plan({ connections: [HELLO, other] });
  assert.equal(r.ok, true);
  assert.equal(r.slug, "ledgerline-2");
});

test("planning never mutates the tenant's existing state", () => {
  const connections = [HELLO];
  const repos = INSTALLATION_REPOS.map((r) => ({ ...r }));
  const before = JSON.stringify({ connections, repos });
  plan({ connections, installationRepos: repos });
  assert.equal(JSON.stringify({ connections, repos }), before);
});

// --- route + page wiring (source pins) ---------------------------------------

const read = (rel) => fs.readFileSync(path.join(__dirname, "..", rel), "utf8");

test("the add route verifies server-side and writes only through the validated path", () => {
  const route = read("app/api/projects/add/route.ts");
  assert.match(route, /getInstallation/);
  assert.match(route, /listInstallationRepos/);
  assert.match(route, /createProjectValidated/);
  assert.doesNotMatch(route, /[^A-Za-z]createProject\(/);
  // onboarding-v2 task 5: nothing is queued here; finishing the project's
  // own steps queues its analysis, which queues the first planning.
  assert.doesNotMatch(route, /enqueueJob/);
  // Adding a project must not disturb the tenant's onboarding state.
  assert.doesNotMatch(route, /saveOnboardingStep/);
});

test("the add page and both entry points exist", () => {
  const page = read("app/hq/projects/add/page.tsx");
  assert.match(page, /AddProjectForm/);
  assert.match(page, /getInstallation/);
  assert.match(read("app/hq/page.tsx"), /\/hq\/projects\/add/);
  assert.match(read("app/hq/sprint/page.tsx"), /\/hq\/projects\/add/);
});
