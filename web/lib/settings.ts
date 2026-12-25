/**
 * Project settings on the web side (openspec project-settings): read a
 * project's settings, write them compare-and-set on `version`, and append one
 * history line per changed path. Mirrors src/minions/settings/ (model.py,
 * store_postgres.py, derive.py); the schema and the words are generated from
 * Python into lib/generated/.
 *
 * A project with no saved row reads as the settings the backfill would write
 * for it (derived from the manifest), never as anything looser.
 */

import type { sql as SqlFn } from "./db";

type Sql = ReturnType<typeof SqlFn>;

export const CONSENT_DAYS = 30;

export type MergePermission = "owner_only" | "crew_low" | "crew_low_medium";
export type SprintPlanPermission = "owner_approves" | "within_policy";
export type Risk = "low" | "medium" | "high";

export type Consent = { consented_at: string; expires_at: string; paused: boolean };

export type ProjectSettings = {
  permissions: {
    merge: MergePermission;
    sprint_plans: SprintPlanPermission;
    direction: "owner_approves";
    issues: {
      auto_approve: Array<{ cls: string; max_risk: Risk }>;
      never_auto_approve: Array<{ cls: string }>;
    };
    consent: Consent | null;
  };
  // onboarding-v2 D4: where the crew's data about the project is kept.
  storage: { mode: StorageMode };
  // ten-sprint-plan D1: the owner's vision, targets and next sprints' goals.
  intent: Intent;
  // team-presets D1: the preset and its resolved seats; null until the owner chooses.
  team: TeamSettings | null;
  // delivery-floor D9: the sprint window's length in hours; null until the owner sets one.
  planning_cadence_hours: number | null;
};

export const PLANNING_CADENCE_MIN_HOURS = 24;
export const PLANNING_CADENCE_MAX_HOURS = 720;

/** A stored planning cadence, or null when it is missing or outside 24–720. */
export function normalizeCadence(raw: unknown): number | null {
  const n = Number(raw);
  return Number.isInteger(n) && n >= PLANNING_CADENCE_MIN_HOURS && n <= PLANNING_CADENCE_MAX_HOURS ? n : null;
}

export type TeamPreset = "lean" | "full";
export type TeamSettings = {
  preset: TeamPreset;
  engineers: number;
  manager: boolean;
  security: boolean;
  ui_healthchecker: boolean;
};

/** A stored team, or null when it is missing or not one we can read. */
export function normalizeTeam(raw: unknown): TeamSettings | null {
  const t = raw as Partial<TeamSettings> | null | undefined;
  if (!t || (t.preset !== "lean" && t.preset !== "full")) return null;
  const n = Number(t.engineers);
  if (!Number.isInteger(n) || n < 1 || n > 5) return null;
  return {
    preset: t.preset,
    engineers: n,
    manager: t.manager === true,
    security: t.security === true,
    ui_healthchecker: t.ui_healthchecker === true,
  };
}

export type SprintGoal = { sprint: number; text: string };
export type Intent = { vision: string; targets: string[]; sprint_goals: SprintGoal[] };

/** Goals are set for at most this many sprints after the current one (GOALS_AHEAD). */
export const GOALS_AHEAD = 4;

export function emptyIntent(): Intent {
  return { vision: "", targets: [], sprint_goals: [] };
}

/**
 * The next 4 sprint numbers after the current one (settings/model.py
 * goals_window). Before the first plan: 0 to 3, as a project's first sprint is 0.
 */
export function goalsWindow(currentSprint: number | null): number[] {
  const start = currentSprint === null ? 0 : currentSprint + 1;
  return Array.from({ length: GOALS_AHEAD }, (_, i) => start + i);
}

/** The project's latest planned sprint number, or null before its first plan. */
export async function currentSprint(db: Sql, tenantId: string, name: string): Promise<number | null> {
  const rows = (await db`
    SELECT MAX(sprint_number) AS n FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND project = ${name} AND sprint_number IS NOT NULL
  `) as Array<{ n: number | null }>;
  const n = rows[0]?.n;
  return n === null || n === undefined ? null : Number(n);
}

export type StorageMode = "minions_default";

export type LoadedSettings = {
  settings: ProjectSettings;
  /** 0 when nothing is saved yet (the settings are derived). */
  version: number;
  source: "saved" | "derived";
  updated_at: string | null;
  updated_by: string | null;
};

export type ConsentState = "none" | "active" | "expired" | "paused";

/** Same rule as Consent.state() in Python. */
export function consentState(consent: Consent | null, nowMs: number): ConsentState {
  if (!consent) return "none";
  if (consent.paused) return "paused";
  const exp = Date.parse(consent.expires_at);
  if (!Number.isFinite(exp) || exp <= nowMs) return "expired";
  return "active";
}

export function defaultSettings(): ProjectSettings {
  return {
    permissions: {
      merge: "owner_only",
      sprint_plans: "owner_approves",
      direction: "owner_approves",
      issues: { auto_approve: [], never_auto_approve: [] },
      consent: null,
    },
    storage: { mode: "minions_default" },
    intent: emptyIntent(),
    team: null,
    planning_cadence_hours: null,
  };
}

const iso = (v: unknown): string | null => {
  if (v === null || v === undefined || v === "") return null;
  const d = v instanceof Date ? v : new Date(String(v));
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
};

/** The manifest's consent fields as a Consent (settings/derive.py manifest_consent). */
export function manifestConsent(manifest: Record<string, unknown>): Consent | null {
  const given = iso(manifest.autonomy_consented_at);
  if (!given) return null;
  let expires = iso(manifest.autonomy_expires_at) ?? given;
  if (Date.parse(expires) <= Date.parse(given)) {
    expires = new Date(Date.parse(given) + 1).toISOString(); // reads as expired
  }
  const paused = manifest.autonomy_paused === true || manifest.autonomy_paused === "true";
  return { consented_at: given, expires_at: expires, paused };
}

/** What the backfill writes for a founder project: crew merges low and medium risk. */
export function founderSettings(nowMs: number): ProjectSettings {
  const s = defaultSettings();
  s.permissions.merge = "crew_low_medium";
  s.permissions.consent = {
    consented_at: new Date(nowMs).toISOString(),
    expires_at: new Date(nowMs + CONSENT_DAYS * 86_400_000).toISOString(),
    paused: false,
  };
  return s;
}

/** What the backfill writes for a tenant project (settings/derive.py derived_settings). */
export function deriveSettings(manifest: Record<string, unknown>, nowMs: number): ProjectSettings {
  const s = defaultSettings();
  const consent = manifestConsent(manifest);
  s.permissions.consent = consent;
  s.permissions.merge = consentState(consent, nowMs) === "active" ? "crew_low_medium" : "owner_only";
  const rules = (k: string) => (Array.isArray(manifest[k]) ? (manifest[k] as Array<Record<string, unknown>>) : []);
  s.permissions.issues.auto_approve = rules("auto_approve")
    .map((r) => ({ cls: String(r.class ?? r.cls ?? ""), max_risk: (r.max_risk as Risk) ?? "low" }))
    .filter((r) => r.cls);
  s.permissions.issues.never_auto_approve = rules("never_auto_approve")
    .map((r) => ({ cls: String(r.class ?? r.cls ?? "") }))
    .filter((r) => r.cls);
  s.planning_cadence_hours = normalizeCadence(manifest.planning_cadence_hours);
  return s;
}

/** Merge a stored document over the defaults, so an older row stays readable. */
function normalizeIntent(raw: unknown): Intent {
  const i = (raw ?? {}) as Partial<Intent>;
  return {
    vision: typeof i.vision === "string" ? i.vision : "",
    targets: Array.isArray(i.targets) ? i.targets.filter((t) => typeof t === "string") : [],
    sprint_goals: Array.isArray(i.sprint_goals)
      ? i.sprint_goals
          .filter((g) => g && Number.isInteger(g.sprint) && typeof g.text === "string")
          .map((g) => ({ sprint: g.sprint, text: g.text }))
          .sort((a, b) => a.sprint - b.sprint)
      : [],
  };
}

export function normalize(raw: unknown): ProjectSettings {
  const s = defaultSettings();
  const doc = raw as
    | {
        permissions?: Partial<ProjectSettings["permissions"]>;
        intent?: unknown;
        team?: unknown;
        planning_cadence_hours?: unknown;
      }
    | null;
  s.intent = normalizeIntent(doc?.intent);
  s.team = normalizeTeam(doc?.team);
  s.planning_cadence_hours = normalizeCadence(doc?.planning_cadence_hours);
  const p = doc?.permissions;
  if (!p) return s;
  return {
    // One storage mode exists; anything else stored is not a mode we know.
    storage: { mode: "minions_default" },
    intent: s.intent,
    team: s.team,
    planning_cadence_hours: s.planning_cadence_hours,
    permissions: {
      ...s.permissions,
      ...p,
      direction: "owner_approves",
      issues: { ...s.permissions.issues, ...(p.issues ?? {}) },
      consent: p.consent ?? null,
    },
  };
}

/**
 * The project's settings: the saved row, else derived from its manifest. A
 * founder project (no tenant_projects row) derives the founder settings.
 */
export async function loadSettings(
  db: Sql,
  tenantId: string,
  name: string,
  opts: { founder?: boolean } = {},
): Promise<LoadedSettings> {
  const saved = (await db`
    SELECT version, settings, updated_at, updated_by FROM project_settings
    WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
  `) as Array<{ version: number; settings: unknown; updated_at: unknown; updated_by: string }>;
  if (saved[0]) {
    return {
      settings: normalize(saved[0].settings),
      version: Number(saved[0].version),
      source: "saved",
      updated_at: iso(saved[0].updated_at),
      updated_by: saved[0].updated_by,
    };
  }
  const rows = (await db`
    SELECT manifest_json FROM tenant_projects
    WHERE tenant_id = ${tenantId} AND COALESCE(manifest_json->>'name', project) = ${name}
    LIMIT 1
  `) as Array<{ manifest_json: Record<string, unknown> | null }>;
  const manifest = rows[0]?.manifest_json;
  return {
    settings:
      !manifest && opts.founder ? founderSettings(Date.now()) : deriveSettings(manifest ?? {}, Date.now()),
    version: 0,
    source: "derived",
    updated_at: null,
    updated_by: null,
  };
}

/** Tracked paths, compared one by one for the history (settings/model.py TRACKED_PATHS). */
export const TRACKED_PATHS = [
  "permissions.merge",
  "permissions.sprint_plans",
  "permissions.direction",
  "permissions.issues.auto_approve",
  "permissions.issues.never_auto_approve",
  "permissions.consent",
  "storage.mode",
  "intent.vision",
  "intent.targets",
  "intent.sprint_goals",
  "planning_cadence_hours",
  "team.preset",
  "team.engineers",
  "team.manager",
  "team.security",
  "team.ui_healthchecker",
] as const;

function at(doc: unknown, path: string): unknown {
  let cur: unknown = doc;
  for (const part of path.split(".")) {
    cur = cur && typeof cur === "object" ? (cur as Record<string, unknown>)[part] : undefined;
  }
  return cur ?? null;
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

export function diffSettings(
  before: ProjectSettings | null,
  after: ProjectSettings,
): Array<{ path: string; before: unknown; after: unknown }> {
  return TRACKED_PATHS.flatMap((path) => {
    const old = before ? at(before, path) : null;
    const now = at(after, path);
    return before === null || !same(old, now) ? [{ path, before: old, after: now }] : [];
  });
}

export class StaleSettingsError extends Error {
  constructor(project: string) {
    super(`The settings for ${project} were changed by someone else. Reload and try again.`);
  }
}

/**
 * Save `next` as version `expectedVersion + 1`. Refused with StaleSettingsError
 * when the stored version moved. `previous` is what the caller read (for the
 * history); for a first save it is the derived settings.
 */
export async function saveSettings(
  db: Sql,
  tenantId: string,
  name: string,
  next: ProjectSettings,
  expectedVersion: number,
  previous: ProjectSettings | null,
  by: string,
): Promise<number> {
  const version = expectedVersion + 1;
  const body = JSON.stringify(next);
  const written =
    expectedVersion === 0
      ? ((await db`
          INSERT INTO project_settings (tenant_id, project, version, settings, updated_at, updated_by)
          VALUES (${tenantId}::uuid, ${name}, ${version}, ${body}::jsonb, NOW(), ${by})
          ON CONFLICT DO NOTHING
          RETURNING version
        `) as Array<{ version: number }>)
      : ((await db`
          UPDATE project_settings
          SET version = ${version}, settings = ${body}::jsonb, updated_at = NOW(), updated_by = ${by}
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name} AND version = ${expectedVersion}
          RETURNING version
        `) as Array<{ version: number }>);
  if (written.length === 0) throw new StaleSettingsError(name);
  for (const change of diffSettings(expectedVersion === 0 ? null : previous, next)) {
    await db`
      INSERT INTO project_settings_changes (tenant_id, project, version, at, by, path, before, after)
      VALUES (${tenantId}::uuid, ${name}, ${version}, NOW(), ${by}, ${change.path},
              ${JSON.stringify(change.before)}::jsonb, ${JSON.stringify(change.after)}::jsonb)
    `;
  }
  return version;
}

export type ConsentAction = "grant" | "withdraw" | "pause" | "resume";

/**
 * A consent change as settings (project-settings D4). Granting is the consent
 * to the crew merge choice: it keeps a crew choice already made, else picks
 * low and medium risk (what consent allowed before settings). Withdrawing
 * returns merges to the owner.
 */
export function applyConsent(s: ProjectSettings, action: ConsentAction, nowMs: number): ProjectSettings {
  const next: ProjectSettings = JSON.parse(JSON.stringify(s));
  const p = next.permissions;
  if (action === "grant") {
    p.consent = {
      consented_at: new Date(nowMs).toISOString(),
      expires_at: new Date(nowMs + CONSENT_DAYS * 86_400_000).toISOString(),
      paused: false,
    };
    if (p.merge === "owner_only") p.merge = "crew_low_medium";
  } else if (action === "withdraw") {
    p.consent = null;
    p.merge = "owner_only";
  } else if (p.consent) {
    p.consent = { ...p.consent, paused: action === "pause" };
  }
  return next;
}

/** Write a consent change through the settings, retrying once on a race. */
export async function saveConsent(
  db: Sql,
  tenantId: string,
  name: string,
  action: ConsentAction,
  by: string,
): Promise<void> {
  for (let attempt = 0; attempt < 2; attempt++) {
    const loaded = await loadSettings(db, tenantId, name);
    const next = applyConsent(loaded.settings, action, Date.now());
    try {
      await saveSettings(db, tenantId, name, next, loaded.version, loaded.settings, by);
      return;
    } catch (err) {
      if (!(err instanceof StaleSettingsError) || attempt === 1) throw err;
    }
  }
}

export type SettingsChangeLine = {
  at: string;
  by: string;
  path: string;
  before: unknown;
  after: unknown;
};

/** The last changes to a project's settings, newest first. */
export async function loadSettingsHistory(
  db: Sql,
  tenantId: string,
  name: string,
  limit = 10,
): Promise<SettingsChangeLine[]> {
  const rows = (await db`
    SELECT at, by, path, before, after FROM project_settings_changes
    WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
    ORDER BY at DESC, id DESC
    LIMIT ${limit}
  `) as Array<{ at: unknown; by: string; path: string; before: unknown; after: unknown }>;
  return rows.map((r) => ({ at: iso(r.at) ?? "", by: r.by, path: r.path, before: r.before, after: r.after }));
}
