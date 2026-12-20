/* eslint-disable @typescript-eslint/no-require-imports */
// "View as tenant" (#287 follow-on): the operator (founder) previews HQ
// exactly as a tenant sees it, read-only. These tests pin the security
// properties, not the pixels:
//   - a non-operator can never activate a preview (cookie ignored);
//   - while previewing, reads resolve the target tenant;
//   - every mutating API call is blocked while a preview cookie exists,
//     at the one choke point (middleware) — the app has no server actions;
//   - exiting (the control route) is never blocked.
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

const preview = load("lib/preview.ts");

const FOUNDER = { tenant_id: "founder-1", clerk_user_id: "clerk-founder", plan: "pro", founder: true, cost_cap_daily_usd: 1, project_cap: 9999, trial_expires_at: null, trial_extensions_used: 0 };
const TENANT_A = { tenant_id: "tenant-a", clerk_user_id: "clerk-a", plan: "free", founder: false, cost_cap_daily_usd: 1, project_cap: 1, trial_expires_at: null, trial_extensions_used: 0 };
const TENANT_B = { tenant_id: "tenant-b", clerk_user_id: "clerk-b", plan: "starter", founder: false, cost_cap_daily_usd: 1, project_cap: 3, trial_expires_at: null, trial_extensions_used: 0 };
const ALL = [FOUNDER, TENANT_A, TENANT_B];

// --- resolvePreviewTenant: who may preview whom --------------------------

test("a non-operator's preview cookie is ignored", () => {
  assert.equal(preview.resolvePreviewTenant(TENANT_A, "tenant-b", TENANT_B), null);
  assert.equal(preview.resolvePreviewTenant(TENANT_A, "tenant-a", TENANT_A), null);
});

test("the founder previews an existing tenant", () => {
  assert.equal(preview.resolvePreviewTenant(FOUNDER, "tenant-a", TENANT_A), TENANT_A);
});

test("no cookie, missing target, or self-preview means no preview", () => {
  assert.equal(preview.resolvePreviewTenant(FOUNDER, null, TENANT_A), null);
  assert.equal(preview.resolvePreviewTenant(FOUNDER, "", TENANT_A), null);
  assert.equal(preview.resolvePreviewTenant(FOUNDER, "ghost", null), null);
  assert.equal(preview.resolvePreviewTenant(FOUNDER, "founder-1", FOUNDER), null);
  // Cookie and looked-up row must agree (defence against a stale cookie).
  assert.equal(preview.resolvePreviewTenant(FOUNDER, "tenant-a", TENANT_B), null);
});

// --- previewWriteBlock: the middleware predicate -------------------------

test("mutating API calls are blocked while a preview cookie is present", () => {
  const cookie = "tenant-a";
  for (const method of ["POST", "PUT", "PATCH", "DELETE"]) {
    assert.equal(
      preview.previewWriteBlock({ method, pathname: "/api/decisions/abc/approve", previewCookie: cookie }),
      true,
      method,
    );
  }
  assert.equal(
    preview.previewWriteBlock({ method: "POST", pathname: "/api/agents/kira/chat", previewCookie: cookie }),
    true,
  );
  assert.equal(
    preview.previewWriteBlock({ method: "POST", pathname: "/api/onboard/projects", previewCookie: cookie }),
    true,
  );
});

test("reads, non-API posts, and the control route are never blocked", () => {
  const cookie = "tenant-a";
  assert.equal(preview.previewWriteBlock({ method: "GET", pathname: "/api/events", previewCookie: cookie }), false);
  assert.equal(preview.previewWriteBlock({ method: "POST", pathname: "/api/admin/preview", previewCookie: cookie }), false);
  assert.equal(preview.previewWriteBlock({ method: "DELETE", pathname: "/api/admin/preview", previewCookie: cookie }), false);
  assert.equal(preview.previewWriteBlock({ method: "POST", pathname: "/hq", previewCookie: cookie }), false);
  assert.equal(preview.previewWriteBlock({ method: "POST", pathname: "/api/decisions/abc/approve", previewCookie: null }), false);
  assert.equal(preview.previewWriteBlock({ method: "POST", pathname: "/api/decisions/abc/approve", previewCookie: "" }), false);
});

test("tenant labels prefer project names and fall back to a short id", () => {
  assert.equal(preview.previewTenantLabel({ tenant_id: "tenant-a", project_names: ["hello-minions"] }), "hello-minions");
  assert.equal(preview.previewTenantLabel({ tenant_id: "tenant-a", project_names: [] }), "Tenant tenant-a");
  assert.equal(preview.previewTenantLabel({ tenant_id: "tenant-a" }), "Tenant tenant-a");
});

// --- lib/tenant.ts: resolution through the real module -------------------

function loadTenant({ sessionClerkId, cookieValue }) {
  const jar = { value: cookieValue };
  const sql = () => async (strings, ...values) => {
    const text = strings.join("?");
    if (text.includes("WHERE clerk_user_id")) {
      const row = ALL.find((t) => t.clerk_user_id === values[0]);
      return row ? [row] : [];
    }
    if (text.includes("WHERE tenant_id")) {
      const row = ALL.find((t) => t.tenant_id === values[0]);
      return row ? [row] : [];
    }
    throw new Error(`unstubbed query: ${text}`);
  };
  return load("lib/tenant.ts", {
    react: { cache: (fn) => fn },
    "@clerk/nextjs/server": { auth: async () => ({ userId: sessionClerkId }) },
    "next/headers": {
      cookies: async () => ({
        get: (name) => (name === preview.PREVIEW_COOKIE_NAME && jar.value ? { value: jar.value } : undefined),
      }),
    },
    "./db": { sql },
    "./writer-stamp": { writerStamp: () => ({ writer_fleet: "web", writer_commit: "test-commit", writer_db: "test-endpoint/test-db" }) },
    "./preview": preview,
  });
}

test("reads resolve the session tenant when no preview is active", async () => {
  const tenant = loadTenant({ sessionClerkId: "clerk-a", cookieValue: null });
  assert.equal((await tenant.getCurrentTenant()).tenant_id, "tenant-a");
  assert.equal(await tenant.getPreviewState(), null);
});

test("while previewing, reads resolve the target tenant — the session tenant is unchanged", async () => {
  const tenant = loadTenant({ sessionClerkId: "clerk-founder", cookieValue: "tenant-a" });
  assert.equal((await tenant.getCurrentTenant()).tenant_id, "tenant-a");
  assert.equal(await tenant.getTenantId(), "tenant-a");
  assert.equal((await tenant.getSessionTenant()).tenant_id, "founder-1");
  const state = await tenant.getPreviewState();
  assert.equal(state.target.tenant_id, "tenant-a");
  assert.equal(state.session.tenant_id, "founder-1");
});

test("a tenant session carrying a preview cookie still resolves only itself", async () => {
  const tenant = loadTenant({ sessionClerkId: "clerk-a", cookieValue: "tenant-b" });
  assert.equal((await tenant.getCurrentTenant()).tenant_id, "tenant-a");
  assert.equal(await tenant.getPreviewState(), null);
});

test("a founder cookie naming a missing or own tenant falls back to the founder view", async () => {
  const ghost = loadTenant({ sessionClerkId: "clerk-founder", cookieValue: "ghost" });
  assert.equal((await ghost.getCurrentTenant()).tenant_id, "founder-1");
  assert.equal(await ghost.getPreviewState(), null);
  const self = loadTenant({ sessionClerkId: "clerk-founder", cookieValue: "founder-1" });
  assert.equal((await self.getCurrentTenant()).tenant_id, "founder-1");
  assert.equal(await self.getPreviewState(), null);
});

// --- source-level wiring: the block and the gate are really in place -----

test("middleware blocks preview writes and the control route checks the session founder", () => {
  const middleware = fs.readFileSync(path.join(__dirname, "..", "middleware.ts"), "utf8");
  assert.match(middleware, /previewWriteBlock/);
  assert.match(middleware, /preview_read_only/);
  const route = fs.readFileSync(path.join(__dirname, "..", "app/api/admin/preview/route.ts"), "utf8");
  assert.match(route, /getSessionTenant/);
  assert.match(route, /session\.founder/);
  assert.match(route, /PREVIEW_COOKIE_NAME/);
  const banner = fs.readFileSync(path.join(__dirname, "..", "components/admin/PreviewBanner.tsx"), "utf8");
  assert.match(banner, /Viewing as tenant/);
  assert.match(banner, /Read-only preview/);
});
