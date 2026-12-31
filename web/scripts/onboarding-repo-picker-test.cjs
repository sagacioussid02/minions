/* eslint-disable @typescript-eslint/no-require-imports */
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
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return exports;
}

const repo = { id: 42, full_name: "demo/trail-notes", default_branch: "main", private: true };
const installUrl = "https://github.example/install";
const unusedComponents = Object.fromEntries(
  ["Projects", "About", "Storage", "Team", "Permissions"].map((step) => [
    `@/components/onboard/Step${step}`,
    {},
  ]),
);

function pageWith(listInstallationRepos, StepRepos, picked = []) {
  return load("app/onboard/page.tsx", {
    ...unusedComponents,
    "next/navigation": { redirect: (url) => assert.fail(`Unexpected redirect to ${url}`) },
    "@/lib/tenant": {
      getCurrentTenant: async () => ({ tenant_id: "tenant-1", project_cap: 1 }),
    },
    "@/lib/onboarding": {
      getOnboarding: async () => ({
        step: "repos",
        payload: { installation_id: 12, repos: picked },
      }),
      viewStep: () => "repos",
    },
    "@/lib/github-app": {
      isGithubAppConfigured: async () => true,
      installUrl: async () => installUrl,
      listInstallationRepos,
    },
    "@/lib/github-installations": {},
    "@/lib/tenant-projects": {},
    "@/lib/settings": {},
    "@/components/onboard/StepRepos": { StepRepos },
  }).default;
}

function picker(refresh, react = React) {
  const { StepRepos } = load("components/onboard/StepRepos.tsx", {
    react,
    "next/navigation": { useRouter: () => ({ refresh }) },
    "./OnboardShell": { OnboardShell: ({ children }) => children },
  });
  return StepRepos;
}

const searchParams = Promise.resolve({});

test("a successful empty installation shows GitHub management, not a lookup error", async () => {
  const page = pageWith(async () => [], picker());
  const html = renderToStaticMarkup(await page({ searchParams }));
  assert.match(html, /No repositories in this installation/);
  assert.match(html, /Add some on GitHub/);
  assert.doesNotMatch(html, /Try again/);
});

test("a successful nonempty installation shows available repositories and the saved selection", async () => {
  const page = pageWith(async () => [repo], picker(), [repo]);
  const html = renderToStaticMarkup(await page({ searchParams }));
  assert.match(html, /demo\/trail-notes/);
  assert.match(html, /checked=""/);
  assert.match(html, /1\/1 selected/);
});

test("a repo absent from the installation does not count towards the cap", async () => {
  const page = pageWith(async () => [repo], picker(), [{ full_name: "demo/old" }]);
  const html = renderToStaticMarkup(await page({ searchParams }));
  assert.match(html, /0\/1 selected/);
  assert.match(html, /<input type="checkbox"\/>/);
  assert.match(html, /disabled=""[^>]*>Continue/);
});

test("lookup failure displays a retry, without repo access changes or a way to continue", async () => {
  const page = pageWith(async () => { throw new Error("upstream details"); }, picker(), [repo]);
  const html = renderToStaticMarkup(await page({ searchParams }));
  assert.match(html, /role="alert"/);
  assert.match(html, /Try again/);
  assert.doesNotMatch(html, /No repositories|Add some on GitHub|Manage on GitHub|Continue|upstream details/);
});

test("retry reruns the current page lookup and keeps the previously picked repo", async () => {
  let requests = 0;
  let refreshed;
  const instances = [];
  let stateIndex = 0;
  const react = {
    useState(initial) {
      const i = stateIndex++;
      if (!(i in instances)) instances[i] = initial;
      return [instances[i], (next) => {
        instances[i] = typeof next === "function" ? next(instances[i]) : next;
      }];
    },
    useTransition: () => [false, (callback) => callback()],
  };
  const render = (element) => {
    stateIndex = 0;
    return element.type(element.props);
  };
  const StepRepos = picker(() => { refreshed = page({ searchParams }); }, react);
  const page = pageWith(async (id) => {
    assert.equal(id, 12);
    requests++;
    if (requests === 1) throw new Error("temporary failure");
    return [repo];
  }, StepRepos, [repo]);

  const error = render(await page({ searchParams }));
  const button = error.props.children[1];
  assert.equal(button.props.children, "Try again");
  button.props.onClick();
  const recovered = await refreshed;
  assert.equal(requests, 2);
  assert.match(renderToStaticMarkup(render(recovered).props.children), /1\/1 selected/);
});
