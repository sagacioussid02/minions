import { redirect } from "next/navigation";
import { sql } from "@/lib/db";
import { loadSettings } from "@/lib/settings";
import { getCurrentTenant } from "@/lib/tenant";
import { listProjects } from "@/lib/tenant-projects";
import { ADD_PROJECT_STEPS, AddProjectFlowProvider } from "@/components/onboard/OnboardFlow";
import { StepAbout } from "@/components/onboard/StepAbout";
import { StepPermissions } from "@/components/onboard/StepPermissions";
import { StepStorage } from "@/components/onboard/StepStorage";
import { StepTeam } from "@/components/onboard/StepTeam";
import type { WizardStep } from "@/lib/onboarding";

export const dynamic = "force-dynamic";
export const metadata = { title: "Set up a new project — minions" };

/**
 * The per-project onboarding steps for a repo added after onboarding
 * (onboarding-v2 task 5): storage, team, permissions, then About, whose
 * completion queues the project's analysis. The same components and routes
 * as onboarding; the choices shown are the project's current settings.
 */
export default async function AddProjectSetupPage({
  searchParams,
}: {
  searchParams: Promise<{ project?: string; step?: string }>;
}) {
  const tenant = await getCurrentTenant();
  const sp = await searchParams;
  const project = (await listProjects(tenant.tenant_id)).find((p) => p.project === sp.project);
  if (!project) redirect("/hq/projects/add");
  const step: WizardStep = ADD_PROJECT_STEPS.includes(sp.step as WizardStep)
    ? (sp.step as WizardStep)
    : "storage";

  const { settings } = await loadSettings(sql(), tenant.tenant_id, project.name, {
    founder: tenant.founder,
  });
  const projects = [project];

  return (
    <AddProjectFlowProvider project={project.project}>
      {step === "storage" && (
        <StepStorage projects={projects} saved={{ [project.project]: settings.storage.mode }} />
      )}
      {step === "team" && (
        <StepTeam
          projects={projects}
          saved={settings.team ? { [project.project]: settings.team } : {}}
        />
      )}
      {step === "permissions" && (
        <StepPermissions
          projects={projects}
          saved={{
            [project.project]: {
              merge: settings.permissions.merge,
              sprint_plans: settings.permissions.sprint_plans,
            },
          }}
        />
      )}
      {step === "about" && <StepAbout projects={projects} isSandbox={tenant.plan === "free"} />}
    </AddProjectFlowProvider>
  );
}
