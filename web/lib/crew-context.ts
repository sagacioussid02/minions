/**
 * What the crew knows (crew-context D5): the eight sections every agent reads
 * before it acts, built from the same records. The line functions port
 * `src/minions/crew_context/lines.py`; the generated JSON carries the fixed
 * text and a sample whose lines the test checks these functions against.
 */
import DATA from "./generated/crew-context.json";
import { consentState, type LoadedSettings, type TeamSettings } from "./settings";
import { seatOn, seatsFor, SEATS, type SeatKind } from "./team";
import STAND_IN_DATA from "./generated/team-presets.json";

export type SectionKey =
  | "dossier"
  | "permissions"
  | "risk"
  | "goal"
  | "plan"
  | "crew"
  | "knowledge"
  | "escalation";

export type Section = {
  key: SectionKey;
  title: string;
  lines: string[];
  source: string | null;
  missing: string | null;
};

export const SECTION_ORDER = DATA.order as SectionKey[];
const TITLES = DATA.titles as Record<SectionKey, string>;
const CAPS = DATA.caps as Record<SectionKey, number>;
const WORDS = DATA.words as Record<string, Record<string, string>>;
const GOAL_SOURCE = DATA.goal_source as Record<string, string>;
const STAND_IN = (STAND_IN_DATA as { stand_in: Record<string, string | null> }).stand_in;
const MAX_LINE_CHARS = 240;
const MAX_SUMMARY = 300;

export function capped(key: SectionKey, lines: string[]): string[] {
  return lines
    .map((l) => (l ?? "").trim())
    .filter((l) => l.length > 0)
    .map((l) => l.slice(0, MAX_LINE_CHARS))
    .slice(0, CAPS[key]);
}

const DIRECTION_SECTIONS: Array<[string, string]> = [
  ["Purpose", "# Purpose"],
  ["Functional requirements", "# Functional requirements"],
  ["Non-functional requirements", "# Non-functional requirements"],
  ["Branching & working agreements", "# Branching & working agreements"],
];

/** Port of `dossiers.accepted.summary_lines`. */
export function summaryLines(markdown: string): string[] {
  const lines = markdown.split(/\r?\n/);
  const out: string[] = [];
  for (const [label, header] of DIRECTION_SECTIONS) {
    const start = lines.findIndex((ln) => ln.trim() === header);
    if (start < 0) continue;
    for (const ln of lines.slice(start + 1)) {
      let text = ln.trim();
      if (text.startsWith("# ")) break;
      text = text.replace(/^[-*]+/, "").trim();
      if (text && !text.startsWith("#")) {
        out.push(`${label}: ${text.slice(0, MAX_SUMMARY)}`);
        break;
      }
    }
  }
  return out;
}

export function dossierLines(published: boolean, summary: string[]): string[] {
  const where = published
    ? "Kept in the repository at PROJECT_DOSSIER.md."
    : "Kept by minions, not in the repository.";
  return capped("dossier", [where, ...summary]);
}

type Rule = { cls: string; max_risk?: string };
export type PermissionsLike = {
  merge: string;
  sprint_plans: string;
  direction: string;
  issues?: { auto_approve?: Rule[]; never_auto_approve?: Rule[] } | null;
};

export function permissionsLines(p: PermissionsLike, consent: string): string[] {
  const lines = [
    `${WORDS.merge[p.merge]} ${DATA.high_risk}`,
    WORDS.consent[consent],
    WORDS.sprint_plans[p.sprint_plans],
    WORDS.direction[p.direction],
  ];
  const ready = p.issues?.auto_approve ?? [];
  if (ready.length) {
    lines.push(`Issues filed ready without the owner: ${ready.map((r) => `${r.cls} up to ${r.max_risk} risk`).join(", ")}.`);
  }
  const never = p.issues?.never_auto_approve ?? [];
  if (never.length) lines.push(`Issues that always go to the owner: ${never.map((r) => r.cls).join(", ")}.`);
  return capped("permissions", lines);
}

export function permissionsSource(source: string, version: number): string {
  return source === "saved" ? `project settings v${version}` : "the project's setup (settings not saved yet)";
}

export type GoalInput = { sprint: number; goal: string; goal_source: string | null; milestone: string | null };

export function goalLines(g: GoalInput): string[] {
  const lines = [`Sprint ${g.sprint}: ${g.goal}`];
  if (g.goal_source && GOAL_SOURCE[g.goal_source]) lines.push(`The goal was ${GOAL_SOURCE[g.goal_source]}.`);
  if (g.milestone) lines.push(`It serves the milestone '${g.milestone}'.`);
  return capped("goal", lines);
}

export type DirectionBody = {
  vision?: string;
  starts_at_sprint?: number;
  milestones?: Array<{ name: string; theme: string; sprints: [number, number] | number[] }>;
};

export function planLines(body: DirectionBody): string[] {
  const start = Number(body.starts_at_sprint || 1);
  const lines = [`Vision: ${body.vision ?? ""}`];
  for (const ms of body.milestones ?? []) {
    const lo = start + Number(ms.sprints[0]) - 1;
    const hi = start + Number(ms.sprints[1]) - 1;
    lines.push(`${ms.name} (sprints ${lo} to ${hi}): ${ms.theme}`);
  }
  return capped("plan", lines);
}

export function planSource(version: number, status: string): string {
  return `direction v${version}, ${status === "approved" ? "approved" : "draft, not approved yet"}`;
}

function seatId(role: string, project: string | null, index: number): string {
  return `${role}@${project ?? "org"}${index > 0 ? `#${index}` : ""}`;
}

export function teamLines(team: TeamSettings, project: string, names: Record<string, string>): string[] {
  const lines = seatsFor(team, project).map((s) => {
    const name = names[seatId(s.role, s.project, s.index)];
    const where = s.scope === "shared" ? " (shared across the owner's projects)" : "";
    return `${name ? `${name}, ` : ""}${s.title}${where}`;
  });
  for (const [kind, standIn] of Object.entries(STAND_IN)) {
    if (!seatOn(team, kind as SeatKind) && standIn) {
      lines.push(
        `No ${SEATS[kind as SeatKind].title} on this team: the ${SEATS[standIn as SeatKind].title} does that work.`,
      );
    }
  }
  return capped("crew", lines);
}

export type LearningInput = { fact: string; role: string; confidence: string; created_at: string };

export function knowledgeLines(records: LearningInput[]): string[] {
  const kept = records
    .filter((r) => r.confidence === "high" || r.confidence === "medium")
    .sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));
  return capped("knowledge", kept.map((r) => `${r.fact} (${r.role})`));
}

function unreadable(what: string): string {
  return `Not available: the ${what} could not be read. Ask before assuming anything about it.`;
}

function section(key: SectionKey, lines: string[], source: string | null, missing: string | null = null): Section {
  return { key, title: TITLES[key], lines: missing ? [] : lines, source, missing };
}

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

async function attempt<T>(fn: () => Promise<T>): Promise<{ ok: true; value: T } | { ok: false }> {
  try {
    return { ok: true, value: await fn() };
  } catch {
    return { ok: false };
  }
}

export type CrewContextInputs = {
  project: string;
  settings: LoadedSettings | null;
  /** The accepted dossier's markdown, null when there is none; undefined when unreadable. */
  dossier: { markdown: string; published: boolean; commit_sha: string } | null | undefined;
  /** Configured names by seat id (agent profiles). */
  names: Record<string, string>;
};

/** The eight sections, from the stored records; an unreadable record is marked, never guessed. */
export async function loadCrewContext(db: Sql, tenantId: string, input: CrewContextInputs): Promise<Section[]> {
  const { project } = input;
  const out: Section[] = [];

  if (input.dossier === undefined) out.push(section("dossier", [], null, unreadable("dossier")));
  else if (input.dossier === null) out.push(section("dossier", ["No accepted dossier yet."], null));
  else
    out.push(
      section(
        "dossier",
        dossierLines(input.dossier.published, summaryLines(input.dossier.markdown)),
        `dossier ${input.dossier.commit_sha.slice(0, 7)}`,
      ),
    );

  const s = input.settings;
  if (!s) out.push(section("permissions", [], null, unreadable("settings")));
  else {
    const p = s.settings.permissions;
    out.push(
      section(
        "permissions",
        permissionsLines(p as PermissionsLike, consentState(p.consent ?? null, Date.now())),
        permissionsSource(s.source, s.version),
      ),
    );
  }

  out.push(section("risk", DATA.risk, "the merge gate's risk checks"));

  const goal = await attempt(
    async () =>
      (await db`
        SELECT id::text AS id, status, sprint_number,
               COALESCE(structured_plan, payload->'structured_plan') AS plan
        FROM decisions
        WHERE tenant_id = ${tenantId}::uuid AND project = ${project}
          AND sprint_number IS NOT NULL
          AND COALESCE(structured_plan, payload->'structured_plan') IS NOT NULL
          AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
        ORDER BY sprint_number DESC, created_at DESC
        LIMIT 1
      `) as Array<{ id: string; status: string; sprint_number: number; plan: Record<string, unknown> | null }>,
  );
  if (!goal.ok) out.push(section("goal", [], null, unreadable("sprint plans")));
  else if (!goal.value[0]?.plan) out.push(section("goal", ["No sprint has been planned yet."], null));
  else {
    const r = goal.value[0];
    const plan = r.plan as Record<string, unknown>;
    out.push(
      section(
        "goal",
        goalLines({
          sprint: Number(r.sprint_number),
          goal: String(plan.goal ?? ""),
          goal_source: (plan.goal_source as string | null) ?? null,
          milestone: (plan.milestone as string | null) ?? null,
        }),
        `sprint plan ${r.id.slice(0, 8)} (${r.status})`,
      ),
    );
  }

  const dir = await attempt(
    async () =>
      (await db`
        SELECT version, status, body FROM project_directions
        WHERE tenant_id = ${tenantId}::uuid AND project = ${project} AND status IN ('approved', 'draft', 'proposed')
        ORDER BY CASE status WHEN 'approved' THEN 0 ELSE 1 END, version DESC
        LIMIT 1
      `) as Array<{ version: number; status: string; body: DirectionBody | string }>,
  );
  if (!dir.ok) out.push(section("plan", [], null, unreadable("ten-sprint plan")));
  else if (!dir.value[0]) out.push(section("plan", ["No ten-sprint plan yet."], null));
  else {
    const d = dir.value[0];
    const body = typeof d.body === "string" ? (JSON.parse(d.body) as DirectionBody) : d.body;
    out.push(section("plan", planLines(body), planSource(Number(d.version), d.status)));
  }

  const team = s?.settings.team ?? null;
  if (!s) out.push(section("crew", [], null, unreadable("crew")));
  else if (!team)
    out.push(
      section("crew", [], null, "No team chosen: the crew reads the roster the project was set up with (see Team above)."),
    );
  else out.push(section("crew", teamLines(team, project, input.names), `team: ${team.preset}`));

  const learning = await attempt(
    async () =>
      (await db`
        SELECT payload->>'fact' AS fact, role, confidence,
               created_at
        FROM agent_learning
        WHERE tenant_id = ${tenantId}::uuid AND project = ${project}
          -- K-5: a retro lesson reaches a prompt only through scoped presentation.
          AND source_type <> 'retro'
          AND superseded_by IS NULL AND (expires_at IS NULL OR expires_at > NOW())
        ORDER BY CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, created_at DESC
        LIMIT 50
      `) as Array<{ fact: string | null; role: string | null; confidence: string; created_at: unknown }>,
  );
  if (!learning.ok) out.push(section("knowledge", [], null, unreadable("crew's learning")));
  else
    out.push(
      section(
        "knowledge",
        knowledgeLines(
          learning.value
            .filter((r) => r.fact)
            .map((r) => ({
              fact: String(r.fact),
              role: String(r.role ?? ""),
              confidence: r.confidence,
              created_at: r.created_at instanceof Date ? r.created_at.toISOString() : String(r.created_at),
            })),
        ),
        "agent learning records",
      ),
    );

  out.push(section("escalation", DATA.escalation, "the question and merge rules"));
  return out;
}
