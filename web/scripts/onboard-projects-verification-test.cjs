/* eslint-disable @typescript-eslint/no-require-imports */
// Onboarding Step B (#535): POST /api/onboard/projects used to create
// tenant projects from the client-submitted repoFullName with no
// server-side check — the hole that put phantom projects (alpha/beta,
// repos that do not exist) into the founder tenant. These tests pin the
// fix, mirroring the Add Project route (#390):
//   - every submitted repo is verified against the tenant's GitHub App
//     installation (fetched server-side) before anything is created;
//   - one unverified repo rejects the whole batch — nothing is created,
//     no answers are saved, the wizard does not advance;
//   - every failure mode fails closed (app not configured, no
//     installation, installation repos unlistable);
//   - writes go through createProjectValidated, never raw createProject.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { compile } = require("./jobs-test-harness.cjs");

const INSTALL_URL = "https://example.invalid/install";
const INSTALLATION_REPOS = [
  { id: 1, full_name: "acme/alpha", name: "alpha", default_branch: "main", private: false },
  { id: 2, full_name: "acme/beta", name: "beta", default_branch: "main", private: true },
];

function setup({
  installation = { installation_id: 42, account_login: "acme" },
  repos = INSTALLATION_REPOS,
  reposError = null,
  appConfigured = true,
} = {}) {
  const sqlCalls = [];
  const recordingSql = async (strings, ...values) => {
    sqlCalls.push({ text: strings.join("?"), values });
    return [];
  };
  const tp = compile("lib/tenant-projects.ts", { "./db": { sql: () => recordingSql }, "./writer-stamp": { writerStamp: () => ({ writer_fleet: "web", writer_commit: "test-commit", writer_db: "test-endpoint/test-db" }) }, });

  const answers = [];
  const steps = [];
  const api = compile("app/api/onboard/projects/route.ts", {
    "next/server": {
      NextResponse: { json: (body, init) => ({ body, status: init?.status ?? 200 }) },
    },
    "@clerk/nextjs/server": {
      currentUser: async () => ({
        primaryEmailAddress: { emailAddress: "owner@example.com" },
        emailAddresses: [{ emailAddress: "owner@example.com" }],
      }),
    },
    "@/lib/tenant": {
      getCurrentTenant: async () => ({
        tenant_id: "tenant-a",
        clerk_user_id: "user_1",
        project_cap: 3,
        plan: "pro",
      }),
    },
    "@/lib/onboarding": {
      nextStep: () => "storage",
      saveOnboardingStep: async (...args) => steps.push(args),
      saveProjectAnswers: async (...args) => answers.push(args),
    },
    "@/lib/tenant-projects": tp,
    "@/lib/github-installations": { getInstallation: async () => installation },
    "@/lib/github-app": {
      isGithubAppConfigured: async () => appConfigured,
      listInstallationRepos: async () => {
        if (reposError) throw reposError;
        return repos;
      },
      installUrl: async () => INSTALL_URL,
    },
  });

  const inserts = () =>
    sqlCalls.filter((c) => /INSERT INTO tenant_projects/.test(c.text)).length;
  return { api, inserts, answers, steps };
}

const form = (name, repoFullName) => ({
  name,
  description: `The ${name} project.`,
  repoFullName,
  defaultBranch: "main",
  weeklyBudgetUsd: 25,
  monthlyBudgetUsd: 100,
});
const post = (api, projects) => api.POST({ json: async () => ({ projects }) });

test("a repo in the installation is created, answers saved, wizard advanced", async () => {
  const { api, inserts, answers, steps } = setup();
  const res = await post(api, [form("Alpha", "acme/alpha")]);
  assert.equal(res.status, 200);
  assert.equal(res.body.ok, true);
  assert.equal(inserts(), 1);
  assert.equal(answers.length, 1);
  assert.equal(steps.length, 1);
});

test("a batch of verified repos creates every project", async () => {
  const { api, inserts, answers } = setup();
  const res = await post(api, [form("Alpha", "acme/alpha"), form("Beta", "acme/beta")]);
  assert.equal(res.status, 200);
  assert.equal(inserts(), 2);
  assert.equal(answers.length, 2);
});

test("a repo outside the installation is refused 403 and nothing is created", async () => {
  const { api, inserts, answers, steps } = setup();
  const res = await post(api, [form("Ghost", "acme/ghost")]);
  assert.equal(res.status, 403);
  assert.equal(res.body.error, "repo_not_in_installation");
  assert.equal(res.body.repo, "acme/ghost");
  assert.equal(res.body.installUrl, INSTALL_URL);
  assert.equal(inserts(), 0);
  assert.equal(answers.length, 0);
  assert.equal(steps.length, 0);
});

test("one bad repo in a batch rejects the batch — the good one is not created either", async () => {
  const { api, inserts, answers, steps } = setup();
  const res = await post(api, [form("Alpha", "acme/alpha"), form("Ghost", "acme/ghost")]);
  assert.equal(res.status, 403);
  assert.equal(res.body.error, "repo_not_in_installation");
  assert.equal(inserts(), 0);
  assert.equal(answers.length, 0);
  assert.equal(steps.length, 0);
});

test("an unlistable installation fails closed: 502 and nothing is created", async () => {
  const { api, inserts, answers } = setup({ reposError: new Error("github down") });
  const res = await post(api, [form("Alpha", "acme/alpha")]);
  assert.equal(res.status, 502);
  assert.equal(res.body.error, "verification_failed");
  assert.equal(inserts(), 0);
  assert.equal(answers.length, 0);
});

test("a tenant with no installation fails closed: 409 and nothing is created", async () => {
  const { api, inserts, answers } = setup({ installation: null });
  const res = await post(api, [form("Alpha", "acme/alpha")]);
  assert.equal(res.status, 409);
  assert.equal(res.body.error, "app_not_installed");
  assert.equal(res.body.installUrl, INSTALL_URL);
  assert.equal(inserts(), 0);
  assert.equal(answers.length, 0);
});

test("an unconfigured GitHub App fails closed: 503 and nothing is created", async () => {
  const { api, inserts } = setup({ appConfigured: false });
  const res = await post(api, [form("Alpha", "acme/alpha")]);
  assert.equal(res.status, 503);
  assert.equal(res.body.error, "app_not_configured");
  assert.equal(inserts(), 0);
});

// --- route wiring (source pins, same style as add-project-test) --------------

test("the Step B route verifies server-side and writes only through the validated path", () => {
  const route = fs.readFileSync(
    path.join(__dirname, "..", "app/api/onboard/projects/route.ts"),
    "utf8",
  );
  assert.match(route, /getInstallation/);
  assert.match(route, /listInstallationRepos/);
  assert.match(route, /createProjectValidated/);
  assert.match(route, /repo_not_in_installation/);
  assert.match(route, /verification_failed/);
  assert.doesNotMatch(route, /[^A-Za-z]createProject\(/);
});
