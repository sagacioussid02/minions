import { NextRequest, NextResponse } from "next/server";
import { currentUser } from "@clerk/nextjs/server";
import { getCurrentTenant } from "@/lib/tenant";
import { getInstallation } from "@/lib/github-installations";
import {
  installUrl,
  isGithubAppConfigured,
  listInstallationRepos,
} from "@/lib/github-app";
import {
  createProjectValidated,
  listProjectConnections,
  planAddProject,
} from "@/lib/tenant-projects";

type AddProjectBody = {
  repoFullName?: string;
  name?: string;
  description?: string;
  goal?: string;
  pocMeans?: string;
};

/**
 * Add a project to an already-onboarded tenant (#390).
 *
 * The repo is verified SERVER-SIDE against the tenant's GitHub App
 * installation: the client names a repo, this route re-lists what the
 * installation can actually access and refuses anything else — a project
 * is never created for an unverified repo, and no token is ever requested
 * from the tenant. The manifest is built and validated by
 * lib/tenant-projects (planAddProject + createProjectValidated), then the
 * first planning and scrum jobs are queued exactly as onboarding's Step C
 * queues them (same dedupe keys, so the scheduler treats them as the
 * first occurrence). Onboarding state is NOT touched — the tenant already
 * completed it. Writes during an operator preview never reach here: the
 * middleware blocks every mutating /api call (preview_read_only).
 */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as AddProjectBody | null;
  const repoFullName = (body?.repoFullName ?? "").trim();
  if (!repoFullName) {
    return NextResponse.json({ error: "repo_required" }, { status: 400 });
  }

  if (!(await isGithubAppConfigured())) {
    return NextResponse.json({ error: "app_not_configured" }, { status: 503 });
  }
  const installation = await getInstallation(tenant.tenant_id);
  if (!installation) {
    return NextResponse.json(
      { error: "app_not_installed", installUrl: await installUrl() },
      { status: 409 },
    );
  }

  // Fail closed: if the installation's repos cannot be listed, membership
  // cannot be verified, so nothing is created.
  let repos;
  try {
    repos = await listInstallationRepos(installation.installation_id);
  } catch (err) {
    console.error("[projects/add] could not list installation repos", err);
    return NextResponse.json({ error: "verification_failed" }, { status: 502 });
  }

  const connections = await listProjectConnections(tenant.tenant_id);

  // Manifest.owner is required Python-side (notify fallback) — same
  // resolution as the onboarding Step B route.
  const user = await currentUser();
  const owner =
    user?.primaryEmailAddress?.emailAddress ??
    user?.emailAddresses[0]?.emailAddress ??
    `${tenant.clerk_user_id}@no-email.invalid`;

  const plan = planAddProject({
    plan: tenant.plan,
    projectCap: tenant.project_cap,
    connections,
    installationRepos: repos,
    repoFullName,
    name: body?.name,
    description: body?.description,
    goal: body?.goal,
    pocMeans: body?.pocMeans,
    owner,
  });
  if (!plan.ok) {
    const status =
      plan.error === "repo_not_in_installation"
        ? 403
        : plan.error === "invalid_manifest"
          ? 500
          : 409;
    return NextResponse.json(
      {
        error: plan.error,
        detail: plan.detail,
        ...(plan.error === "repo_not_in_installation"
          ? { installUrl: await installUrl() }
          : {}),
        ...(plan.error === "project_cap_reached" ? { cap: tenant.project_cap } : {}),
      },
      { status },
    );
  }

  await createProjectValidated(tenant.tenant_id, plan.slug, plan.manifest);

  // Nothing is queued here (onboarding-v2 task 5): the owner goes through the
  // project's own steps next, and finishing them queues its analysis, which
  // queues the first planning. If the owner stops halfway, the scheduler's
  // backstop analyses a project that has no dossier.
  return NextResponse.json({ ok: true, project: plan.slug });
}
