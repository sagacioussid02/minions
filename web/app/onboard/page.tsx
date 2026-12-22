import { redirect } from "next/navigation";
import { getCurrentTenant } from "@/lib/tenant";
import {
  getOnboarding,
  projectAnswers,
  saveOnboardingStep,
  viewStep,
} from "@/lib/onboarding";
import {
  installUrl,
  isGithubAppConfigured,
  installationAccountLogin,
  listInstallationRepos,
} from "@/lib/github-app";
import { saveInstallation } from "@/lib/github-installations";
import { listProjects, type PickedRepo } from "@/lib/tenant-projects";
import { StepRepos } from "@/components/onboard/StepRepos";
import { StepProjects, type ProjectForm } from "@/components/onboard/StepProjects";
import { StepAbout, type AboutAnswers } from "@/components/onboard/StepAbout";
import { StepStorage } from "@/components/onboard/StepStorage";
import { StepTeam } from "@/components/onboard/StepTeam";
import { StepPermissions, type PermissionAnswers } from "@/components/onboard/StepPermissions";
import { normalizeTeam, type StorageMode, type TeamSettings } from "@/lib/settings";

export const dynamic = "force-dynamic";
export const metadata = { title: "Welcome to minions — set up" };

export default async function OnboardPage({
  searchParams,
}: {
  searchParams: Promise<{ installation_id?: string; view?: string }>;
}) {
  const tenant = await getCurrentTenant();
  const sp = await searchParams;

  // Return from the GitHub App install (Setup URL). Record the installation,
  // stash its id on the wizard payload, then bounce to a clean URL. The
  // Setup URL also fires on installation *updates* (adding a repo), so an
  // already-onboarded tenant lands here too (#392): record the installation
  // and send them back to HQ — never reset their wizard step.
  if (sp.installation_id) {
    const installationId = Number(sp.installation_id);
    if (Number.isFinite(installationId)) {
      const login = await installationAccountLogin(installationId).catch(() => "");
      await saveInstallation(tenant.tenant_id, installationId, login);
      await saveOnboardingStep(tenant.tenant_id, "repos", { installation_id: installationId });
    }
    const { step } = await getOnboarding(tenant.tenant_id);
    redirect(step === "complete" ? "/hq" : "/onboard");
  }

  const { step: furthest, payload } = await getOnboarding(tenant.tenant_id);
  if (furthest === "complete") redirect("/hq");
  // onboarding-v2 D1: an earlier step opened from the step bar, with its
  // saved answers; the furthest step reached does not change.
  const step = viewStep(furthest, sp.view);
  const saved = <T,>(s: "projects" | "about") =>
    Object.keys((payload.projects as Record<string, unknown> | undefined) ?? {})
      .map((slug) => projectAnswers<T>(payload, slug, s))
      .filter((x): x is T => !!x);

  if (step === "projects") {
    const repos = (payload.repos as PickedRepo[] | undefined) ?? [];
    return <StepProjects repos={repos} saved={saved<ProjectForm>("projects")} furthest={furthest} />;
  }
  if (step === "storage") {
    const projects = await listProjects(tenant.tenant_id);
    const modes = Object.fromEntries(
      projects
        .map((p) => [p.project, projectAnswers<{ mode: StorageMode }>(payload, p.project, "storage")?.mode])
        .filter(([, m]) => m),
    ) as Record<string, StorageMode>;
    return <StepStorage projects={projects} saved={modes} furthest={furthest} />;
  }
  if (step === "team") {
    const projects = await listProjects(tenant.tenant_id);
    const teams = Object.fromEntries(
      projects
        .map((p) => [p.project, normalizeTeam(projectAnswers(payload, p.project, "team"))])
        .filter(([, t]) => t),
    ) as Record<string, TeamSettings>;
    return <StepTeam projects={projects} saved={teams} furthest={furthest} />;
  }
  if (step === "permissions") {
    const projects = await listProjects(tenant.tenant_id);
    const answers = Object.fromEntries(
      projects
        .map((p) => [p.project, projectAnswers<PermissionAnswers>(payload, p.project, "permissions")])
        .filter(([, a]) => a),
    ) as Record<string, PermissionAnswers>;
    return <StepPermissions projects={projects} saved={answers} furthest={furthest} />;
  }
  if (step === "about") {
    const projects = await listProjects(tenant.tenant_id);
    return (
      <StepAbout
        projects={projects}
        isSandbox={tenant.plan === "free"}
        saved={saved<AboutAnswers>("about")}
        furthest={furthest}
      />
    );
  }

  // step === "repos"
  if (!(await isGithubAppConfigured())) {
    return (
      <StepRepos installUrl={null} repos={null} cap={tenant.project_cap} selected={[]} furthest={furthest} />
    );
  }
  const installationId = payload.installation_id as number | undefined;
  if (!installationId) {
    return (
      <StepRepos
        installUrl={await installUrl()}
        repos={null}
        cap={tenant.project_cap}
        selected={[]}
        furthest={furthest}
      />
    );
  }
  // A failed lookup is not evidence that this installation has no repos.
  const repos = await listInstallationRepos(installationId).catch(() => "unavailable" as const);
  const selected = ((payload.repos as PickedRepo[] | undefined) ?? []).map((r) => r.full_name);
  return (
    <StepRepos
      installUrl={await installUrl()}
      repos={repos}
      cap={tenant.project_cap}
      selected={selected}
      furthest={furthest}
    />
  );
}
