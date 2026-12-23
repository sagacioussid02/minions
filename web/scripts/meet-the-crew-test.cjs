/* eslint-disable @typescript-eslint/no-require-imports */
// "Meet your crew" overlay (owner direction, Dec 16, 2026): ONE overlay
// on Home introducing the crew in the org's real shape — a section per
// project with its dedicated pod, then leadership and the shared
// specialists — every roster member with a hello composed
// deterministically from stored fields (name, role, the project or
// projects their scope covers, specialties), a portrait of their own,
// auto-opening once per tenant per browser, with a persistent reopen
// control. These tests pin the member derivation, the identity
// resolution (no raw agent ids), the grouping, the scoped intros, the
// distinct portraits, the seen-flag logic, and the component wiring.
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
const roles = load("lib/roles.ts");
const team = load("lib/team.ts", {
  "./generated/team-presets.json": { default: require("../lib/generated/team-presets.json") },
});
const roster = load("lib/roster.ts", { "./team": team });
const avatar = load("lib/avatar.ts");
const meet = load("lib/meet-the-crew.ts", {
  "./lively-home": lively,
  "./roles": roles,
  "./roster": roster,
  "./avatar": avatar,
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
  // One overlay window, list form, honestly framed: dedicated project
  // crews plus the shared bench — never one crew across all projects.
  assert.ok(componentSource.includes('role="dialog"'));
  assert.ok(componentSource.includes('aria-modal="true"'));
  assert.ok(componentSource.includes("Meet your crew"));
  assert.ok(componentSource.includes("A dedicated crew for each project"));
  assert.ok(!componentSource.includes("One crew works across all your projects"));
  assert.ok(componentSource.includes("<ul"));
  // Grouped sections, derived in lib/meet-the-crew, and each member
  // renders with the portrait assigned to them personally.
  assert.ok(componentSource.includes("crewSections(shown)"));
  assert.ok(componentSource.includes("Shared specialists"));
  assert.ok(componentSource.includes("src={m.portrait}"));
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

// --- The founder's screenshot (Dec 22, 2026): the flat list showed raw
// agent ids as names ("initiative:manager@sonicrochet"), title-cased raw
// role keys ("Initiative:manager", "Po"), one shared photo for every
// initiative manager, and the shared-specialist hello on dedicated
// members. The fixture below is that roster, rebuilt.

const SHOT_AGENTS = [
  agent({ id: "manager@shared", display_name: "Hana", role: "manager", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
  agent({ id: "engineer@twin", display_name: "Vera", role: "engineer", project: "twin" }),
  agent({ id: "initiative:manager@sonicrochet", display_name: null, role: "initiative:manager", project: "sonicrochet" }),
  agent({ id: "initiative:manager@sidspace", display_name: null, role: "initiative:manager", project: "sidspace" }),
  agent({ id: "initiative:manager@quantumanic", display_name: null, role: "initiative:manager", project: "quantumanic" }),
  agent({ id: "initiative:manager@AaaG", display_name: null, role: "initiative:manager", project: "AaaG" }),
  agent({ id: "po@sidspace", display_name: null, role: "po", project: "sidspace" }),
  agent({ id: "product_owner@shared", display_name: "Skye", role: "product_owner", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
  agent({ id: "ceo@shared", display_name: "Dara", role: "ceo", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
  agent({ id: "cto@shared", display_name: "Ines", role: "cto", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
  agent({ id: "managing_director@shared", display_name: "Omar", role: "managing_director", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
  agent({ id: "principal_engineer@shared", display_name: "Kira", role: "principal_engineer", project: null, status: "available", in_flight: false, last_event_at: null, last_event: null }),
];

const SHOT_PROFILES = [
  // Profiles are filed under the canonical seat id; the seat the
  // initiative crew attributes must resolve through it.
  profile({ agent_id: "manager@sidspace", role: "manager", display_name: "Mira", specialties: [] }),
  profile({ agent_id: "manager@sonicrochet", role: "manager", display_name: "Theo", specialties: [] }),
  profile({ agent_id: "product_owner@sidspace", role: "product_owner", display_name: "Aria", specialties: [] }),
  // No manager@quantumanic / manager@AaaG profile: the shared bench's
  // profile (manager@shared) covers those seats, as the name registry
  // documents.
  profile({ agent_id: "manager@shared", role: "manager", display_name: "Hana", specialties: [] }),
];

test("crew-prefixed and shorthand roles resolve to canonical roles", () => {
  assert.equal(meet.normalizeCrewRole("initiative:manager"), "manager");
  assert.equal(meet.normalizeCrewRole("po"), "product_owner");
  assert.equal(meet.normalizeCrewRole("engineer"), "engineer");
  assert.equal(meet.normalizeCrewRole(" Initiative:Manager "), "manager");
});

test("no raw agent id or raw role key reaches the overlay", () => {
  const rows = meet.crewIntros(SHOT_AGENTS, SHOT_PROFILES);
  assert.equal(rows.length, SHOT_AGENTS.length);
  for (const row of rows) {
    assert.ok(!row.name.includes("@"), `name is a raw id: ${row.name}`);
    assert.ok(!row.name.includes(":"), `name carries a crew prefix: ${row.name}`);
    assert.ok(!row.intro.includes("@"), `intro leaks an id: ${row.intro}`);
    assert.ok(!row.intro.includes("initiative:"), `intro leaks a prefix: ${row.intro}`);
  }
  const byId = new Map(rows.map((r) => [r.agentId, r]));
  // Named through the profile filed under the canonical seat id.
  assert.equal(byId.get("initiative:manager@sidspace").name, "Mira");
  assert.equal(byId.get("initiative:manager@sidspace").role, "manager");
  assert.equal(byId.get("initiative:manager@sonicrochet").name, "Theo");
  // Named through the shared bench's profile where the seat has none.
  assert.equal(byId.get("initiative:manager@quantumanic").name, "Hana");
  assert.equal(byId.get("initiative:manager@AaaG").name, "Hana");
  // The shorthand PO seat resolves to the product owner, by name and role.
  assert.equal(byId.get("po@sidspace").name, "Aria");
  assert.equal(byId.get("po@sidspace").role, "product_owner");
});

test("the overlay groups dedicated pods per project, then leadership and shared specialists", () => {
  const rows = meet.crewIntros(SHOT_AGENTS, SHOT_PROFILES);
  const sections = meet.crewSections(rows);
  const kinds = sections.map((s) => (s.kind === "project" ? `project:${s.project}` : s.kind));
  assert.equal(
    [...kinds].join(","),
    "project:twin,project:sonicrochet,project:sidspace,project:quantumanic,project:AaaG,leadership,shared",
  );
  const inSection = (kind, project) =>
    sections
      .find((s) => s.kind === kind && (project === undefined || s.project === project))
      .members.map((m) => m.agentId);
  assert.equal(inSection("project", "sidspace").join(","), "initiative:manager@sidspace,po@sidspace");
  assert.equal(inSection("project", "sonicrochet").join(","), "initiative:manager@sonicrochet");
  assert.equal(inSection("leadership").join(","), "ceo@shared,cto@shared,managing_director@shared");
  // The bench manager and product owner sit with the shared bench, and
  // the principal engineer is a shared specialist — none of them are
  // filed under a project they don't belong to.
  assert.equal(inSection("shared").join(","), "manager@shared,product_owner@shared,principal_engineer@shared");
  // Everyone who appears today still appears, exactly once.
  const all = sections.flatMap((s) => s.members.map((m) => m.agentId)).sort();
  assert.equal([...all].join(","), SHOT_AGENTS.map((a) => a.id).sort().join(","));
});

test("intros name the member's actual scope, never a blanket org line for a dedicated seat", () => {
  const rows = meet.crewIntros(SHOT_AGENTS, SHOT_PROFILES);
  const byId = new Map(rows.map((r) => [r.agentId, r]));
  const mira = byId.get("initiative:manager@sidspace");
  assert.ok(mira.intro.includes("sidspace's Manager"), mira.intro);
  assert.ok(mira.intro.includes("I run sidspace's sprints day to day."), mira.intro);
  assert.ok(!mira.intro.includes("every project"), mira.intro);
  const aria = byId.get("po@sidspace");
  assert.ok(aria.intro.includes("sidspace's Product Owner"), aria.intro);
  // A shared specialist names the projects they support — the tenant's
  // real projects, in roster order.
  const kira = byId.get("principal_engineer@shared");
  assert.ok(
    kira.intro.includes("across twin, sonicrochet, sidspace, quantumanic and AaaG"),
    kira.intro,
  );
  // Two dedicated seats of the same role on different projects never
  // share an intro line.
  assert.notEqual(
    byId.get("initiative:manager@sidspace").intro,
    byId.get("initiative:manager@sonicrochet").intro,
  );
});

test("every distinct member renders a distinct portrait; the same member keeps theirs", () => {
  const rows = meet.crewIntros(SHOT_AGENTS, SHOT_PROFILES);
  const portraits = rows.map((r) => r.portrait);
  assert.equal(new Set(portraits).size, rows.length, "distinct people, distinct photos");
  // The four initiative managers of the screenshot no longer share a face.
  const initiative = rows.filter((r) => r.agentId.startsWith("initiative:"));
  assert.equal(new Set(initiative.map((r) => r.portrait)).size, initiative.length);
  // The canonical seat of a role keeps the role's cast portrait — the
  // same photo that member shows on every other surface.
  const byId = new Map(rows.map((r) => [r.agentId, r]));
  assert.equal(byId.get("manager@shared").portrait, avatar.AVATAR_CAST.manager);
  assert.equal(byId.get("product_owner@shared").portrait, avatar.AVATAR_CAST.product_owner);
  assert.equal(byId.get("ceo@shared").portrait, avatar.AVATAR_CAST.ceo);
  // Stable across loads and independent of roster order: the same
  // member set, shuffled, deals the same portrait to the same person.
  const again = meet.crewIntros([...SHOT_AGENTS].reverse(), SHOT_PROFILES);
  for (const row of again) {
    assert.equal(row.portrait, byId.get(row.agentId).portrait, row.agentId);
  }
});
