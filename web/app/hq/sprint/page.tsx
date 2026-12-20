import { tenantRitualStates } from "@/lib/job-queries";
import Link from "next/link";
import { Suspense } from "react";
import { SprintBoard } from "@/components/sprint/SprintBoard";
import { AmbientParticles } from "@/components/AmbientParticles";
import { listActiveAgents, listSprintBoard } from "@/lib/queries";
import type { AgentState, SprintWindow } from "@/lib/schemas";
import { sql } from "@/lib/db";
import { loadSprintAudits, type SprintAuditView } from "@/lib/sprint-audit";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

const WINDOWS = new Set<SprintWindow>([
  "this_week",
  "last_week",
  "last_30d",
  "last_90d",
  "all",
]);

export default async function SprintPage({
  searchParams,
}: {
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  // SSR the exact board the URL asks for, so a shared/bookmarked link paints
  // the right project + window without a fetch flash. The client (SprintBoard)
  // keeps everything else in the URL from here.
  const sp = await searchParams;
  const project = typeof sp.project === "string" ? sp.project : null;
  const windowParam = typeof sp.window === "string" ? sp.window : "";
  const window = WINDOWS.has(windowParam as SprintWindow)
    ? (windowParam as SprintWindow)
    : "last_30d";
  const tenant = await getCurrentTenant();
  const tenantId = tenant.tenant_id;
  const [board, planning] = await Promise.all([
    listSprintBoard(project ?? undefined, window),
    tenant.founder ? [] : tenantRitualStates(sql(), tenantId, "weekly_planning").catch(() => []),
  ]);
  const briefProjects = planning.filter((s) => s.state === "launch_brief").map((s) => s.project);
  // Best-effort: the crew strip (#294) degrades to task-only names without it.
  const agents = await listActiveAgents().catch(() => [] as AgentState[]);
  // sprint-audit: verdicts are read here, not in the 5s board refetch; they
  // change once per sprint. A failed read shows the board without them.
  const audits = await loadSprintAudits(sql(), tenantId, project).catch(
    () => ({}) as Record<string, SprintAuditView>,
  );
  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="relative flex-1 overflow-hidden">
        <AmbientParticles />
        <div className="relative flex flex-col gap-4 p-6">
          <div className="flex justify-end">
            <Link
              href="/hq/projects/add"
              className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--accent)] hover:underline"
            >
              Add a project →
            </Link>
          </div>
          <Suspense fallback={null}>
            <SprintBoard
              initial={board}
              initialProject={project}
              initialWindow={window}
              initialAgents={agents}
              initialAudits={audits}
              launchBriefProjects={briefProjects}
            />
          </Suspense>
        </div>
      </main>
    </div>
  );
}
