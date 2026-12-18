/* eslint-disable @typescript-eslint/no-require-imports */
// "Meet your crew" overlay (owner direction, Dec 16, 2026): ONE list-form
// overlay on Home introducing the org's crew — every roster member with a
// hello composed deterministically from stored fields (role +
// specialties), auto-opening once per tenant per browser, with a
// persistent reopen control. These tests pin the member derivation, the
// intro composition, the seen-flag logic, and the component wiring.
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
const lively = load("lib/lively-home.ts", { "./sentry": sentry, "./schemas": schemas, "./decisions-inbox": decisionsInbox });
const roles = load("lib/roles.ts");
const meet = load("lib/meet-the-crew.ts", {
  "./lively-home": lively,
  "./roles": roles,
});

function agent(overrides) {
  return {
    id: "engineer@hello-minions",
    display_name: "Eli",
    role: "engineer",
    role_tier: "engineering",
    project: "hello-minions",
    tier: "sonnet",
    seats: 1,
    last_event_at: "2026-12-16T10:00:00.000Z",
    last_event: "crew_started",
    last_error: null,
    last_output: null,
    last_decision_id: null,
    in_flight: true,
    errored: false,
    cost_today_usd: 0,
    status: "running",
    detail: null,
    recent_events: [],
    live_run: null,
    ...overrides,
  };
}

function profile(overrides) {
  return {
    agent_id: "engineer@hello-minions",
    role: "engineer",
    display_name: "Eli",
    persona: "You are Eli.",
    joined_sprint: 3,
    specialties: [],
    stats: {
      prs_opened: 0,
      prs_merged: 0,
      reviews_received: 0,
      blockers_hit: 0,
      last_active_at: null,
    },
    updated_at: "2026-12-16T10:00:00.000Z",
    ...overrides,
  };
}

const AGENTS = [
  agent({}),
  agent({
    id: "product_owner@shared",
    display_name: "Pavi",
    role: "product_owner",
    project: null,
    status: "available",
    in_flight: false,
    last_event_at: null,
    last_event: null,
  }),
  agent({
    id: "code_auditor@shared",
    display_name: null,
    role: "code_auditor",
    project: null,
    status: "available",
    in_flight: false,
    last_event_at: null,
    last_event: null,
  }),
];

const PROFILES = [
  profile({ specialties: ["typescript", "ci pipelines"] }),
  // Keyed by the bare seat id — the join must still find it.
  profile({
    agent_id: "product_owner@shared",
    role: "product_owner",
    display_name: "Pavi",
    specialties: ["roadmaps"],
  }),
  profile({
    agent_id: "code_auditor@shared",
    role: "code_auditor",
    display_name: "Ada",
    specialties: [],
  }),
];

test("the overlay lists every roster member as a row with name, role, intro", () => {
  const rows = meet.crewIntros(AGENTS, PROFILES);
  assert.equal(rows.length, AGENTS.length);
  const byId = new Map(rows.map((r) => [r.agentId, r]));
  for (const a of AGENTS) {
    const row = byId.get(a.id);
    assert.ok(row, `missing row for ${a.id}`);
    assert.ok(row.name.length > 0, `empty name for ${a.id}`);
    assert.equal(row.role, a.role);
    assert.ok(row.intro.length > 0, `empty intro for ${a.id}`);
    assert.ok(row.intro.includes(row.name), `intro must greet as the member: ${row.intro}`);
  }
});

test("intro composition uses the stored specialties", () => {
  const rows = meet.crewIntros(AGENTS, PROFILES);
  const eli = rows.find((r) => r.agentId === "engineer@hello-minions");
  assert.ok(eli.intro.includes("typescript"));
  assert.ok(eli.intro.includes("ci pipelines"));
  assert.ok(eli.intro.includes("Engineer"));
  const pavi = rows.find((r) => r.agentId === "product_owner@shared");
  assert.ok(pavi.intro.includes("roadmaps"), "seat-id profile join must feed the intro");
});

test("a member with no specialties still gets a composed, non-empty hello", () => {
  const line = meet.crewIntroLine({ name: "Ada", role: "code_auditor", specialties: [] });
  assert.ok(line.startsWith("Hi, I'm Ada"));
  assert.ok(line.includes("Code Auditor"));
  // And through the full derivation: the profile's display name rescues a
  // member whose activity rows never stamped one (name would be the id).
  const rows = meet.crewIntros(AGENTS, PROFILES);
  const ada = rows.find((r) => r.agentId === "code_auditor@shared");
  assert.equal(ada.name, "Ada");
  assert.ok(ada.intro.includes("Ada"));
  assert.ok(!ada.intro.includes("@"), "the raw agent id is not an introduction");
});

test("the seen flag suppresses auto-open; an empty roster never opens", () => {
  assert.equal(meet.shouldAutoOpenCrewIntro(false, 3), true);
  assert.equal(meet.shouldAutoOpenCrewIntro(true, 3), false);
  assert.equal(meet.shouldAutoOpenCrewIntro(false, 0), false);
  assert.equal(meet.shouldAutoOpenCrewIntro(true, 0), false);
});

test("the seen key is namespaced per tenant", () => {
  const a = meet.meetCrewSeenKey("tenant-a");
  const b = meet.meetCrewSeenKey("tenant-b");
  assert.notEqual(a, b);
  assert.ok(a.includes("tenant-a"));
  assert.equal(meet.meetCrewSeenKey(null), "minions:meet-the-crew-seen");
  assert.equal(meet.meetCrewSeenKey(undefined), "minions:meet-the-crew-seen");
});

const componentSource = fs.readFileSync(
  path.join(__dirname, "../components/home/MeetTheCrew.tsx"),
  "utf8",
);
const pageSource = fs.readFileSync(
  path.join(__dirname, "../app/hq/page.tsx"),
  "utf8",
);

test("the component wires the overlay: dialog, dismiss, seen flag, empty guard", () => {
  // Empty roster: neither the auto-open nor the control renders.
  assert.ok(componentSource.includes("if (members.length === 0) return null"));
  // One overlay window, list form, honestly framed as the org's crew.
  assert.ok(componentSource.includes('role="dialog"'));
  assert.ok(componentSource.includes('aria-modal="true"'));
  assert.ok(componentSource.includes("Meet your crew"));
  assert.ok(componentSource.includes("across all your projects"));
  assert.ok(componentSource.includes("<ul"));
  // Dismiss: Escape and backdrop click.
  assert.ok(componentSource.includes('e.key === "Escape"'));
  assert.ok(componentSource.includes("onClick={() => setOpen(false)}"));
  // Seen flag: read before auto-opening, written through the tenant key.
  assert.ok(componentSource.includes("meetCrewSeenKey(tenantId)"));
  assert.ok(componentSource.includes("localStorage.getItem(seenKey)"));
  assert.ok(componentSource.includes("localStorage.setItem(seenKey"));
  assert.ok(componentSource.includes("shouldAutoOpenCrewIntro(seenAt !== null, members.length)"));
  // team-presets D6: it reopens for members who said hello since it was seen.
  assert.ok(componentSource.includes("crewToShow(members, hellos, seenAt)"));
  // The persistent reopen control, in the strip's pill voice.
  assert.ok(componentSource.includes("Meet the crew"));
  assert.ok(componentSource.includes("border-dashed"));
});

test("Home feeds the overlay from the roster reads it already makes", () => {
  assert.ok(pageSource.includes("listAgentProfiles()"));
  assert.ok(pageSource.includes("crewIntros(agents, profiles)"));
  assert.ok(
    pageSource.includes("<MeetTheCrew members={crewMembers} tenantId={tenant.tenant_id} hellos={crewHellos} />"),
  );
});
