/**
 * Progress against the ten-sprint plan (leadership-kpis D6). One read of the
 * stored records, shown on the project page and read by the Product Owner when
 * it answers "how are we progressing, and what happens next?", so both say the
 * same thing. Sprints are numbers; nothing here promises a date.
 */
import { type DirectionBody, planSource } from "@/lib/crew-context";
import { formatValue, loadKpiPanel, loadOutcomes, type KpiPanelData, type OutcomeView } from "@/lib/kpis";
import { auditLine, loadSprintAudits, type SprintAuditView } from "@/lib/sprint-audit";
import type { SprintGoal } from "@/lib/settings";
import { currentSprint } from "@/lib/settings";
import { loadUpcomingRituals, type UpcomingRitual } from "@/lib/upcoming-rituals";

export const HORIZON = 10;

export type DirectionRow = { version: number; status: string; body: DirectionBody };

export type PlanProgress = {
  plan: { state: "none" | "approved" | "draft"; version: number | null; source: string | null; vision: string | null };
  sprint: {
    /** The project's latest planned sprint number, or null before the first plan. */
    current: number | null;
    /** Where that falls in the ten-sprint plan (1 to 10); null when outside it or no plan. */
    inPlan: number | null;
    /** The plan has run past its tenth sprint. */
    pastHorizon: boolean;
  };
  milestone: { name: string; theme: string; from: number; to: number } | null;
  /** The owner's pinned goals from the current sprint on. */
  goals: SprintGoal[];
  /** The last three audited sprints, newest first. */
  audits: Array<{ sprint: number | null; verdict: string; line: string; reasons: string[] }>;
  kpis: string[];
  outcomes: string[];
  /** What happens next, in the order it will. */
  next: string[];
};

export type ProgressInput = {
  direction: DirectionRow | null;
  currentSprint: number | null;
  goals: SprintGoal[];
  audits: SprintAuditView[];
  kpis: KpiPanelData | null;
  outcomes: OutcomeView[];
  rituals: UpcomingRitual[];
};

export function buildPlanProgress(i: ProgressInput): PlanProgress {
  const d = i.direction;
  const start = d ? Number(d.body.starts_at_sprint || 1) : null;
  const cur = i.currentSprint;
  const rel = d && start !== null && cur !== null ? cur - start + 1 : null;
  const inPlan = rel !== null && rel >= 1 && rel <= HORIZON ? rel : null;
  const pastHorizon = rel !== null && rel > HORIZON;

  const abs = (n: number) => (start as number) + n - 1;
  const ms =
    d && inPlan !== null
      ? (d.body.milestones ?? []).find((m) => Number(m.sprints[0]) <= inPlan && inPlan <= Number(m.sprints[1])) ?? null
      : null;
  const milestone = ms ? { name: ms.name, theme: ms.theme, from: abs(Number(ms.sprints[0])), to: abs(Number(ms.sprints[1])) } : null;

  const goals = [...i.goals].filter((g) => cur === null || g.sprint >= cur).sort((a, b) => a.sprint - b.sprint);
  const audits = [...i.audits]
    .sort((a, b) => (b.sprint_number ?? 0) - (a.sprint_number ?? 0) || b.created_at.localeCompare(a.created_at))
    .slice(0, 3)
    .map((a) => ({ sprint: a.sprint_number, verdict: a.verdict, line: auditLine(a), reasons: a.reasons.map((r) => r.text) }));

  const kpis = (i.kpis?.kpis ?? [])
    .filter((k) => k.active)
    .map((k) =>
      k.value === null
        ? `${k.label}: not measured (${k.reason ?? "no value yet"})`
        : `${k.label}: ${formatValue(k.value, k.unit)}${k.change === null ? "" : `, ${k.change > 0 ? "+" : ""}${k.change} over 14 days`}${k.target === null ? "" : `, target ${formatValue(k.target, k.unit)} ${k.onTarget ? "met" : "not met"}`}`,
    );
  if (i.kpis?.stale) kpis.push("These KPI values are stale: the daily pass has not run in over 36 hours.");
  const outcomes = i.outcomes
    .filter((o) => o.active)
    .map((o) =>
      o.value === null
        ? `${o.label}: not reported yet`
        : `${o.label}: ${formatValue(o.value, o.unit)}, reported by you on ${o.reportedOn}`,
    );

  const next: string[] = [];
  for (const r of i.rituals.slice(0, 2)) next.push(`${r.label}: ${r.when}`);
  const upcomingGoal = goals.find((g) => cur === null || g.sprint > cur) ?? goals[0];
  if (upcomingGoal) next.push(`Sprint ${upcomingGoal.sprint} goal, set by you: ${upcomingGoal.text}`);
  if (milestone && cur !== null && cur === milestone.to) {
    const after = (d?.body.milestones ?? []).find((m) => Number(m.sprints[0]) === (inPlan as number) + 1);
    next.push(after ? `Sprint ${cur} is the last of ${milestone.name}; ${after.name} starts with sprint ${cur + 1}.` : `Sprint ${cur} is the last sprint of the plan.`);
  }
  if (pastHorizon) next.push("The ten-sprint plan has run its course; a new one is due.");
  const last = audits[0];
  if (last && (last.verdict === "thin" || last.verdict === "invalid")) {
    next.push(`Sprint ${last.sprint ?? "before"} was judged ${last.verdict}: the next plan has to say what it does about it.`);
  }
  if (next.length === 0) next.push("Nothing is queued yet.");

  return {
    plan: d
      ? { state: d.status === "approved" ? "approved" : "draft", version: d.version, source: planSource(d.version, d.status), vision: d.body.vision ?? null }
      : { state: "none", version: null, source: null, vision: null },
    sprint: { current: cur, inPlan, pastHorizon },
    milestone,
    goals,
    audits,
    kpis,
    outcomes,
    next,
  };
}

/** The same facts as plain sentences, for the Product Owner's answers. */
export function progressLines(p: PlanProgress): string[] {
  const out: string[] = [];
  if (p.plan.state === "none") out.push("There is no ten-sprint plan yet, so there is nothing to measure progress against.");
  else {
    out.push(`The plan is ${p.plan.source}.`);
    if (p.sprint.inPlan !== null && p.milestone)
      out.push(`We are on sprint ${p.sprint.current}, which is sprint ${p.sprint.inPlan} of ${HORIZON}, in ${p.milestone.name} (sprints ${p.milestone.from} to ${p.milestone.to}): ${p.milestone.theme}.`);
    else if (p.sprint.current !== null) out.push(`We are on sprint ${p.sprint.current}, outside the plan's ${HORIZON} sprints.`);
    else out.push("No sprint has been planned yet.");
  }
  for (const a of p.audits) out.push(a.line + (a.reasons[0] ? ` ${a.reasons[0]}` : ""));
  if (p.kpis.length) out.push(`KPIs: ${p.kpis.join("; ")}.`);
  if (p.outcomes.length) out.push(`Your targets: ${p.outcomes.join("; ")}.`);
  out.push(`Next: ${p.next.join(" ")}`);
  return out;
}

type Db = Parameters<typeof currentSprint>[0];

export async function loadPlanProgress(
  db: Db,
  tenant: { tenant_id: string; founder: boolean },
  project: string,
  goals: SprintGoal[],
  now = new Date(),
): Promise<PlanProgress> {
  const tid = tenant.tenant_id;
  const [dir, cur, audits, kpis, outcomes, rituals] = await Promise.all([
    (db`
      SELECT version, status, body FROM project_directions
      WHERE tenant_id = ${tid}::uuid AND project = ${project} AND status IN ('approved', 'draft', 'proposed')
      ORDER BY CASE status WHEN 'approved' THEN 0 ELSE 1 END, version DESC LIMIT 1
    ` as unknown as Promise<Array<{ version: number; status: string; body: DirectionBody | string }>>).catch(() => []),
    currentSprint(db, tid, project).catch(() => null),
    loadSprintAudits(db, tid, project).catch(() => ({})),
    loadKpiPanel(db, tid, project, now.getTime()).catch(() => null),
    loadOutcomes(db, tid, project).catch(() => []),
    loadUpcomingRituals(db, tenant, now).then((rs) => rs.filter((r) => r.project === project)).catch(() => []),
  ]);
  const row = dir[0];
  return buildPlanProgress({
    direction: row ? { version: Number(row.version), status: row.status, body: typeof row.body === "string" ? JSON.parse(row.body) : row.body } : null,
    currentSprint: cur,
    goals,
    audits: Object.values(audits),
    kpis,
    outcomes,
    rituals,
  });
}
