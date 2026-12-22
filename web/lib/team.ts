/**
 * Team presets (team-presets D2, D3), the web twin of src/minions/team/.
 *
 * The presets and the seat catalog come from lib/generated/team-presets.json
 * (generated from Python; a drift test keeps the two in step), so the
 * console shows exactly the seats the runtime builds. A seat's id is the
 * agent name the runtime gives its role: `engineer@proj#1`, and
 * `qa_engineer@org` for a shared seat. The roster keys shared seats as
 * `<role>@shared`, as it always has.
 *
 * Pure: no database, no React. lib/queries.ts reads the teams and calls these.
 * Site Sentry's activity (crew `site_sentry`) is read as the
 * `ui_healthchecker` role and shows only when a team has that seat.
 */
import data from "./generated/team-presets.json";
import type { TeamPreset, TeamSettings } from "./settings";

export type SeatKind =
  | "product_owner"
  | "principal_engineer"
  | "manager"
  | "engineer"
  | "qa"
  | "auditor"
  | "security"
  | "ui_healthchecker";

type SeatSpec = { title: string; scope: "project" | "shared"; role: string; roles: string[]; required: boolean };

export const SEATS = data.seats as Record<SeatKind, SeatSpec>;
export const SEAT_ORDER = Object.keys(data.seats) as SeatKind[];
export const PRESETS = data.presets as Record<TeamPreset, Omit<TeamSettings, "preset">>;
export const DEFAULT_PRESET = data.default_preset as TeamPreset;
export const ENGINEERS = data.engineers as { min: number; max: number };
const LEADERSHIP = new Set<string>(data.leadership);
const STAND_IN = data.stand_in as Partial<Record<SeatKind, SeatKind | null>>;

export type Seat = {
  kind: SeatKind;
  title: string;
  role: string;
  scope: "project" | "shared";
  project: string | null;
  index: number;
};

export function teamFromPreset(preset: TeamPreset): TeamSettings {
  return { preset, ...PRESETS[preset] };
}

/** True when the seats differ from the preset's. */
export function isAdjusted(team: TeamSettings): boolean {
  const p = PRESETS[team.preset];
  return (
    team.engineers !== p.engineers ||
    team.manager !== p.manager ||
    team.security !== p.security ||
    team.ui_healthchecker !== p.ui_healthchecker
  );
}

export function seatOn(team: TeamSettings, kind: SeatKind): boolean {
  if (SEATS[kind].required) return true;
  if (kind === "manager") return team.manager;
  if (kind === "security") return team.security;
  if (kind === "ui_healthchecker") return team.ui_healthchecker;
  return true;
}

function seat(kind: SeatKind, project: string | null, index = 0): Seat {
  const spec = SEATS[kind];
  return { kind, title: spec.title, role: spec.role, scope: spec.scope, project, index };
}

export function projectSeats(team: TeamSettings, project: string): Seat[] {
  const out: Seat[] = [];
  for (const kind of SEAT_ORDER) {
    if (SEATS[kind].scope !== "project" || !seatOn(team, kind)) continue;
    const n = kind === "engineer" ? team.engineers : 1;
    for (let i = 0; i < n; i++) out.push(seat(kind, project, i));
  }
  return out;
}

export function sharedSeats(team: TeamSettings): Seat[] {
  return SEAT_ORDER.filter((k) => SEATS[k].scope === "shared" && seatOn(team, k)).map((k) => seat(k, null));
}

/** Everyone who works on the project: its own seats, then the shared ones. */
export function seatsFor(team: TeamSettings, project: string): Seat[] {
  return [...projectSeats(team, project), ...sharedSeats(team)];
}

/** The shared seats any of these teams has, each once. */
export function workspaceSharedSeats(teams: Record<string, TeamSettings>): Seat[] {
  const on = new Set<SeatKind>();
  for (const t of Object.values(teams)) for (const s of sharedSeats(t)) on.add(s.kind);
  return SEAT_ORDER.filter((k) => on.has(k)).map((k) => seat(k, null));
}

/** The seat that does this role's work; null for leadership or an unknown role. */
export function seatOf(role: string): SeatKind | null {
  if (LEADERSHIP.has(role)) return null;
  for (const kind of SEAT_ORDER) if (SEATS[kind].roles.includes(role)) return kind;
  return null;
}

/**
 * Where an activity row for (role, project) shows on the roster.
 *  - unchanged: the project has no team (and the role is not the new seat role);
 *  - a seat: the seat that does this role's work now, or its stand-in;
 *  - null: nobody on the roster does this work (Site Sentry with no UI
 *    Healthchecker seat stays a system job and is not shown as a member).
 */
export function seatTarget(
  role: string,
  project: string | null,
  teams: Record<string, TeamSettings>,
): { role: string; project: string | null } | null {
  const kind = seatOf(role);
  const shared = workspaceSharedSeats(teams);
  const team = project !== null ? teams[project] : undefined;
  if (!team) {
    if (kind === "ui_healthchecker") {
      return shared.some((s) => s.kind === kind) ? { role: SEATS[kind].role, project: null } : null;
    }
    // A shared row (no project) in a workspace with teams lands on that seat.
    if (project === null && kind !== null && SEATS[kind].scope === "shared") {
      if (shared.some((s) => s.kind === kind)) return { role: SEATS[kind].role, project: null };
    }
    return { role, project };
  }
  if (kind === null) return { role, project };
  const target = seatOn(team, kind) ? kind : (STAND_IN[kind] ?? null);
  if (target === null) {
    // The project lacks the seat and it has no stand-in; another project's
    // shared seat may still do it (shared seats are workspace-wide).
    if (SEATS[kind].scope === "shared" && shared.some((s) => s.kind === kind)) {
      return { role: SEATS[kind].role, project: null };
    }
    return null;
  }
  const spec = SEATS[target];
  return { role: spec.role, project: spec.scope === "shared" ? null : project };
}

type ActivityLike = {
  project: string | null;
  role: string;
  last_event_at: Date | null;
  errored_recently: boolean | null;
  in_flight?: boolean | null;
  cost_today_usd?: number;
  display_name?: string | null;
};

/**
 * Activity rows moved onto the seats that do the work (seatTarget), one row
 * per seat: the freshest row's fields win, flags are OR-ed, spend is summed,
 * and the seat's own role's name is kept when it has one.
 */
export function rowsOnSeats<R extends ActivityLike>(rows: R[], teams: Record<string, TeamSettings>): R[] {
  // With no team anywhere the roster is today's; Site Sentry stays a job.
  if (Object.keys(teams).length === 0) return rows.filter((r) => r.role !== SEATS.ui_healthchecker.role);
  const out = new Map<string, R>();
  for (const r of rows) {
    const t = seatTarget(r.role, r.project, teams);
    if (t === null) continue;
    const moved = { ...r, role: t.role, project: t.project };
    const key = `${t.role}@${t.project ?? "shared"}`;
    const prev = out.get(key);
    if (!prev) {
      out.set(key, moved);
      continue;
    }
    const newer = (moved.last_event_at?.getTime() ?? 0) > (prev.last_event_at?.getTime() ?? 0);
    const base = newer ? moved : prev;
    const own = r.role === t.role ? r.display_name : undefined;
    out.set(key, {
      ...base,
      errored_recently: Boolean(prev.errored_recently) || Boolean(moved.errored_recently),
      ...(prev.in_flight !== undefined || moved.in_flight !== undefined
        ? { in_flight: Boolean(prev.in_flight) || Boolean(moved.in_flight) }
        : {}),
      ...(prev.cost_today_usd !== undefined || moved.cost_today_usd !== undefined
        ? { cost_today_usd: (prev.cost_today_usd ?? 0) + (moved.cost_today_usd ?? 0) }
        : {}),
      display_name: own ?? prev.display_name ?? moved.display_name ?? null,
    });
  }
  return [...out.values()];
}

/** The roster key an event for (role, project) shows under, or null when no member does it. */
export function seatKey(role: string, project: string | null, teams: Record<string, TeamSettings>): string | null {
  if (Object.keys(teams).length === 0) {
    return role === SEATS.ui_healthchecker.role ? null : `${role}@${project ?? "shared"}`;
  }
  const t = seatTarget(role, project, teams);
  return t === null ? null : `${t.role}@${t.project ?? "shared"}`;
}
