import { redirect } from "next/navigation";
import { getCurrentTenant } from "@/lib/tenant";
import { getInstallation, saveInstallation } from "@/lib/github-installations";
import {
  installUrl,
  isGithubAppConfigured,
  installationAccountLogin,
  listInstallationRepos,
  type GhRepo,
} from "@/lib/github-app";
import { listProjectConnections } from "@/lib/tenant-projects";
import { AddProjectForm } from "@/components/projects/AddProjectForm";

export const dynamic = "force-dynamic";
export const metadata = { title: "Add a project — minions" };

const btnPrimary =
  "inline-block rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90";

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="relative flex-1 px-6 py-6">
        <div className="mx-auto w-full max-w-3xl">
          <h1 className="mb-1 font-mono text-lg tracking-tight">add a project</h1>
          <p className="mb-6 text-xs text-[var(--text-muted)]">
            Connect another repository from your GitHub App installation. Next
            you choose where its data is kept and what the crew may do without
            you; then the crew reads its code and plans its first sprint.
          </p>
          {children}
        </div>
      </main>
    </div>
  );
}

/**
 * Tenant-facing add-project flow (#390). Before this page, a tenant's
 * projects were only what the signup wizard created — there was no way to
 * add a second one. Repo access is the tenant's existing GitHub App
 * installation: the list below is what the installation can actually
 * access (fetched server-side), and the submit route re-verifies
 * membership before creating anything.
 */
export default async function AddProjectPage({
  searchParams,
}: {
  searchParams: Promise<{ installation_id?: string }>;
}) {
  const tenant = await getCurrentTenant();
  const sp = await searchParams;

  // Return from the GitHub App install (Setup URL), same as /onboard:
  // record the installation for this tenant, then bounce to a clean URL.
  if (sp.installation_id) {
    const installationId = Number(sp.installation_id);
    if (Number.isFinite(installationId)) {
      const login = await installationAccountLogin(installationId).catch(() => "");
      await saveInstallation(tenant.tenant_id, installationId, login);
    }
    redirect("/hq/projects/add");
  }

  if (!(await isGithubAppConfigured())) {
    return (
      <Shell>
        <p className="text-sm leading-relaxed text-[var(--text-muted)]">
          The minions GitHub App isn&apos;t configured for this deployment
          yet, so repositories can&apos;t be connected. This is a one-time
          setup the workspace operator (founder) does at{" "}
          <code>/admin/github-app</code> — if you&apos;re a beta user, ask
          your operator to finish that step, then reload this page.
        </p>
      </Shell>
    );
  }

  const installation = await getInstallation(tenant.tenant_id);
  if (!installation) {
    const url = await installUrl();
    return (
      <Shell>
        <p className="mb-6 text-sm leading-relaxed text-[var(--text-muted)]">
          Install the minions GitHub App and choose the repositories it may
          work on. You can change this anytime from GitHub.
        </p>
        <a href={url} className={btnPrimary}>
          Install the GitHub App →
        </a>
      </Shell>
    );
  }

  const connections = await listProjectConnections(tenant.tenant_id);
  if (connections.length >= tenant.project_cap) {
    return (
      <Shell>
        <p className="text-sm leading-relaxed text-[var(--text-muted)]">
          Your plan allows {tenant.project_cap}{" "}
          {tenant.project_cap === 1 ? "project" : "projects"}, and you already
          have {connections.length} connected (
          {connections.map((c) => c.name).join(", ")}). Remove one or upgrade
          your plan to add another.
        </p>
      </Shell>
    );
  }

  let repos: GhRepo[] | null = null;
  try {
    repos = await listInstallationRepos(installation.installation_id);
  } catch {
    repos = null;
  }
  if (repos === null) {
    return (
      <Shell>
        <p className="text-sm leading-relaxed text-[var(--text-muted)]">
          Your repositories couldn&apos;t be loaded from GitHub just now, so
          nothing can be verified or connected. Reload this page to try
          again.
        </p>
      </Shell>
    );
  }

  return (
    <Shell>
      <AddProjectForm
        repos={repos}
        connected={connections.map((c) => c.repo)}
        installUrl={await installUrl()}
      />
    </Shell>
  );
}
