import { NextRequest, NextResponse } from "next/server";
import { currentUser } from "@clerk/nextjs/server";
import { getCurrentTenant } from "@/lib/tenant";
import { nextStep, saveOnboardingStep, saveProjectAnswers } from "@/lib/onboarding";
import { getInstallation } from "@/lib/github-installations";
import {
  installUrl,
  isGithubAppConfigured,
  listInstallationRepos,
} from "@/lib/github-app";
import {
  buildManifest,
  createProjectValidated,
  exceedsProjectCap,
  listProjectConnections,
  validateManifestShape,
} from "@/lib/tenant-projects";

type ProjectForm = {
  name: string;
  description: string;
  repoFullName: string;
  defaultBranch: string;
  weeklyBudgetUsd: number;
  monthlyBudgetUsd: number;
  goal?: string;
  pocMeans?: string;
};

const slug = (s: string) =>
  s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

/** Step B submit: create tenant_projects (cap-enforced), save the answers, advance. */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as { projects?: ProjectForm[] } | null;
  const projects = body?.projects ?? [];

  if (projects.length === 0) {
    return NextResponse.json({ error: "no projects" }, { status: 400 });
  }
  for (const p of projects) {
    if (!p.name?.trim() || !p.repoFullName?.trim()) {
      return NextResponse.json({ error: "name and repo are required" }, { status: 400 });
    }
  }

  // Verify EVERY submitted repo against the tenant's GitHub App
  // installation before anything is created (#535) — the same server-side
  // check the Add Project route runs (#390), with the same error
  // vocabulary. This route used to take the client's repoFullName on
  // faith, which is how phantom projects (alpha/beta: repos that do not
  // exist) got into the founder tenant. All-or-nothing: one unverified
  // repo rejects the whole batch with nothing created, and every failure
  // mode fails closed.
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
  let repos;
  try {
    repos = await listInstallationRepos(installation.installation_id);
  } catch (err) {
    console.error("[onboard/projects] could not list installation repos", err);
    return NextResponse.json({ error: "verification_failed" }, { status: 502 });
  }
  const unverified = projects.find(
    (p) => !repos.some((r) => r.full_name === p.repoFullName),
  );
  if (unverified) {
    return NextResponse.json(
      {
        error: "repo_not_in_installation",
        repo: unverified.repoFullName,
        installUrl: await installUrl(),
      },
      { status: 403 },
    );
  }

  // Defense-in-depth cap check (the wizard already caps repo selection).
  // Projects the tenant already has do not count again (#392): the wizard can be
  // re-entered with its connected project in the list.
  const existing = (await listProjectConnections(tenant.tenant_id)).map((c) => c.project);
  if (
    exceedsProjectCap(
      existing,
      projects.map((p) => slug(p.name)),
      tenant.project_cap,
    )
  ) {
    return NextResponse.json(
      { error: "project_cap_reached", cap: tenant.project_cap },
      { status: 409 },
    );
  }

  // Manifest.owner is required Python-side (used as a notify fallback if the
  // Clerk email lookup fails at run time) — resolve it once here rather than
  // leaving it unset and failing Manifest validation for every tenant project.
  const user = await currentUser();
  // Clerk should always have an email (GitHub OAuth requires one), but if it
  // somehow doesn't, fall back to a clearly-non-deliverable placeholder
  // (RFC 2606 .invalid TLD) rather than the Clerk user id, which isn't
  // email-shaped and would break the Python-side notify fallback silently.
  const owner =
    user?.primaryEmailAddress?.emailAddress ??
    user?.emailAddresses[0]?.emailAddress ??
    `${tenant.clerk_user_id}@no-email.invalid`;

  // Free-tier lifetime limits remain separate from the budgets the owner set.
  const isSandbox = tenant.plan === "free";
  const SANDBOX_LIFETIME_BUDGET_USD = 2.0;

  // Build and shape-validate every manifest BEFORE writing any of them,
  // so a bad entry can never leave a partial batch behind; the writes
  // themselves go through createProjectValidated (the #390 gate).
  const entries = projects.map((p) => ({
    form: p,
    project: slug(p.name),
    manifest: buildManifest({
      name: p.name,
      description: p.description ?? "",
      repoFullName: p.repoFullName,
      defaultBranch: p.defaultBranch || "main",
      weeklyBudgetUsd: Number(p.weeklyBudgetUsd) || 25,
      monthlyBudgetUsd: Number(p.monthlyBudgetUsd) || 100,
      owner,
      sandboxBudgetUsd: isSandbox ? SANDBOX_LIFETIME_BUDGET_USD : undefined,
      brief: { goal: p.goal, poc_means: p.pocMeans },
    }),
  }));
  for (const e of entries) {
    const problem = validateManifestShape(e.manifest);
    if (problem) {
      return NextResponse.json(
        { error: "invalid_manifest", detail: problem },
        { status: 500 },
      );
    }
  }

  for (const e of entries) {
    const project = e.project;
    await createProjectValidated(tenant.tenant_id, project, e.manifest);
    // onboarding-v2 D2: kept per project so a return visit shows them.
    await saveProjectAnswers(tenant.tenant_id, project, "projects", { ...e.form });
  }

  await saveOnboardingStep(tenant.tenant_id, nextStep("projects"), {});
  return NextResponse.json({ ok: true });
}
