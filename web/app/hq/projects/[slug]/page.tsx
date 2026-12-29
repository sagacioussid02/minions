import Link from "next/link";
import { NowStrip } from "@/components/project/NowStrip";
import { SettingsSection } from "@/components/project/SettingsSection";
import { AuditDetails } from "@/components/sprint/AuditChip";
import { FloorLine } from "@/components/sprint/FloorLine";
import { LeadLine } from "@/components/sprint/LeadLine";
import { DossierPanel } from "@/components/project/DossierPanel";
import { loadProjectDossier } from "@/lib/dossier";
import { lastSprintAudit } from "@/lib/sprint-audit";
import { latestSprintFloor } from "@/lib/sprint-floor";
import { latestSprintLead } from "@/lib/sprint-lead";
import { sql } from "@/lib/db";
import { currentSprint, goalsWindow, loadSettings, loadSettingsHistory } from "@/lib/settings";
import { formFromIntent } from "@/lib/intent";
import { IntentPanel } from "@/components/project/IntentPanel";
import { TeamPanel } from "@/components/project/TeamPanel";
import { teamPanel } from "@/lib/team-panel";
import { listAgentProfiles } from "@/lib/queries";
import { WhatChanged } from "@/components/project/WhatChanged";
import { loadProjectPage, resolveProject } from "@/lib/project-page";
import { getCurrentTenant } from "@/lib/tenant";
import { CrewContextPanel } from "@/components/project/CrewContextPanel";
import { loadCrewContext } from "@/lib/crew-context";
import { KpiPanel } from "@/components/project/KpiPanel";
import { PlanProgressPanel } from "@/components/project/PlanProgressPanel";
import { loadPlanProgress } from "@/lib/plan-progress";
import { loadKpiPanel, loadOutcomes } from "@/lib/kpis";
import { OutcomePanel } from "@/components/project/OutcomePanel";
import { PeQueuePanel } from "@/components/project/PeQueuePanel";
import { loadPeQueue } from "@/lib/pe-queue";

export const dynamic = "force-dynamic";
export const metadata = { title: "Project" };

/**
 * One project (project-direction A3): what changed since minions started.
 * Its sprints and PRs stay on the Sprint board.
 */
export default async function ProjectPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const tenant = await getCurrentTenant();
  const project = await resolveProject(tenant.tenant_id, decodeURIComponent(slug));

  if (!project) {
    return (
      <main className="mx-auto w-full max-w-3xl px-6 py-6">
        <h1 className="text-lg font-semibold text-[var(--text-primary)]">No project found</h1>
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          This workspace has no project by that name. See the{" "}
          <Link href="/hq/sprint" className="text-[var(--accent)] hover:underline">
            Sprint board
          </Link>{" "}
          or{" "}
          <Link href="/hq/projects/add" className="text-[var(--accent)] hover:underline">
            add a project
          </Link>
          .
        </p>
      </main>
    );
  }

  const data = await loadProjectPage(tenant.tenant_id, project);
  const db = sql();
  const [settings, history] = await Promise.all([
    loadSettings(db, tenant.tenant_id, project.name, { founder: tenant.founder }).catch(() => null),
    loadSettingsHistory(db, tenant.tenant_id, project.name).catch(() => null),
  ]);
  const profiles = await listAgentProfiles().catch(() => []);
  const lastAudit = await lastSprintAudit(db, tenant.tenant_id, project.name).catch(() => null);
  const floor = await latestSprintFloor(db, tenant.tenant_id, project.name).catch(() => null);
  const lead = await latestSprintLead(db, tenant.tenant_id, project.name).catch(() => null);
  const dossier = await loadProjectDossier(tenant.tenant_id, project, db).catch(() => null);
  const goalWindow = goalsWindow(await currentSprint(db, tenant.tenant_id, project.name).catch(() => null));
  const names = Object.fromEntries(
    profiles.filter((p) => p.display_name).map((p) => [p.agent_id, p.display_name as string]),
  );
  const crewContext = await loadCrewContext(db, tenant.tenant_id, {
    project: project.name,
    settings,
    dossier:
      dossier === null
        ? undefined
        : dossier.dossier
          ? {
              markdown: dossier.dossier.markdown,
              published: dossier.repo !== null,
              commit_sha: dossier.dossier.commit_sha,
            }
          : null,
    names,
  }).catch(() => null);
  const peQueue = await loadPeQueue(db, tenant.tenant_id, project.name).catch(() => []);
  const kpis = await loadKpiPanel(db, tenant.tenant_id, project.name).catch(() => null);
  const outcomes = await loadOutcomes(db, tenant.tenant_id, project.name).catch(() => []);
  const progress = await loadPlanProgress(db, tenant, project.name, settings?.settings.intent.sprint_goals ?? []).catch(() => null);
  // The platform switch, when the web can see it (the same variable the worker reads).
  const autonomyOff = (process.env.MINIONS_AUTONOMY ?? "").trim().toLowerCase() === "off";
  return (
    <main className="mx-auto w-full max-w-3xl px-6 py-6">
      <div className="flex flex-col gap-5">
        <div>
          <p className="text-xs text-[var(--text-muted)]">
            <Link href="/hq" className="hover:text-[var(--accent)]">
              Home
            </Link>{" "}
            / Projects
          </p>
          <h1 className="mt-1 text-lg font-semibold text-[var(--text-primary)]">{project.name}</h1>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            Sprints and pull requests are on the{" "}
            <Link href="/hq/sprint" className="text-[var(--accent)] hover:underline">
              Sprint board
            </Link>
            .
          </p>
        </div>
        <NowStrip live={data.live} lastFinishedAt={data.lastFinishedAt} now={Date.now()} />
        <WhatChanged
          baseline={data.baseline}
          summary={data.summary}
          merged={data.merged}
          newestMergeAt={data.newestMergeAt}
          inProgress={data.inProgress}
          numbers={data.numbers}
        />
        {progress && <PlanProgressPanel progress={progress} />}
        {settings && (
          <IntentPanel
            project={project.name}
            intent={settings.settings.intent}
            version={settings.version}
            window={goalWindow}
            form={formFromIntent(settings.settings.intent, goalWindow)}
          />
        )}
        {settings && (
          <TeamPanel
            project={project.name}
            version={settings.version}
            team={settings.settings.team}
            data={teamPanel(project.name, settings.settings.team, profiles)}
          />
        )}
        {kpis && <KpiPanel project={project.name} data={kpis} />}
        {outcomes.length > 0 && <OutcomePanel project={project.name} outcomes={outcomes} />}
        <PeQueuePanel questions={peQueue} />
        {dossier && <DossierPanel data={dossier} />}
        {crewContext && <CrewContextPanel sections={crewContext} />}
        {(floor || lead) && (
          <section
            aria-label="Delivery floor"
            className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
          >
            <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Delivery floor</h2>
            {floor && <FloorLine floor={floor} />}
            {lead && <LeadLine lead={lead} />}
          </section>
        )}
        {lastAudit && (
          <section
            aria-label="Last sprint audit"
            className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
          >
            <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Last sprint audit</h2>
            <AuditDetails audit={lastAudit} repoUrl={null} />
          </section>
        )}
        <SettingsSection
          key={settings?.version ?? -1}
          project={project.name}
          loaded={settings}
          history={history}
          autonomyOff={autonomyOff}
          nowMs={Date.now()}
        />
      </div>
    </main>
  );
}
