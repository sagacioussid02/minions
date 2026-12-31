/**
 * Post the hellos for a saved team change (team-presets D6), in the same
 * request as the save. Best effort: a failure here never undoes the save;
 * it is logged, and the team change itself is in the settings history.
 */
import type { sql as SqlFn } from "./db";
import { loadTeams } from "./queries";
import type { TeamSettings } from "./settings";
import { hellosFor } from "./team-hello";

type Sql = ReturnType<typeof SqlFn>;

export async function postHellos(
  db: Sql,
  tenantId: string,
  project: string,
  before: TeamSettings | null,
  after: TeamSettings,
): Promise<number> {
  try {
    const teams = await loadTeams(tenantId);
    const rows = (await db`
      SELECT agent_id, display_name FROM agent_profiles
      WHERE tenant_id = ${tenantId} AND display_name IS NOT NULL AND display_name <> ''
    `) as Array<{ agent_id: string; display_name: string }>;
    const names = new Map(rows.map((r) => [r.agent_id, r.display_name]));
    const hellos = hellosFor(project, before, after, teams, names);
    const now = Date.now();
    for (const h of hellos) {
      const payload = { ...h, summary: h.intro, agents: [h.role] };
      await db`
        INSERT INTO activity_log (ts, event, project, decision_id, crew, run_id, error, payload, tenant_id)
        VALUES (
          NOW(), 'crew_hello', ${project}, '', 'team',
          ${`crew-hello-${project}-${h.agent_id}-${now}`}, NULL,
          ${JSON.stringify(payload)}::jsonb, ${tenantId}
        )
      `;
    }
    return hellos.length;
  } catch (err) {
    console.error("[team hello]", err);
    return 0;
  }
}
