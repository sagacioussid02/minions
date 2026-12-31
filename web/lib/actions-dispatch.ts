/**
 * Fire a GitHub Actions workflow_dispatch for a tenant-scoped cron
 * (tenant_bootstrap.yml, tenant_execute_approved.yml, ...). Best-effort:
 * never throws — a dispatch failure shouldn't block the web request that
 * triggered it (onboarding completion, decision approval). Requires
 * MINIONS_ACTIONS_DISPATCH_TOKEN (a GitHub PAT scoped to actions:write on
 * this repo only). Returns false when no dispatch was accepted.
 */

const DISPATCH_REPO = "sagacioussid02/minions";

export async function dispatchTenantWorkflow(
  workflow: string,
  inputs: Record<string, string>,
  repo: string = DISPATCH_REPO,
): Promise<boolean> {
  const token = process.env.MINIONS_ACTIONS_DISPATCH_TOKEN;
  if (!token) {
    console.error(`[actions-dispatch] ${workflow}: dispatch token is not configured`);
    return false;
  }
  try {
    const res = await fetch(
      `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref: "main", inputs }),
      },
    );
    if (!res.ok) {
      console.error(`[actions-dispatch] ${workflow} -> ${res.status}: ${await res.text()}`);
      return false;
    }
    return true;
  } catch (err) {
    // best-effort — see comment above, but still worth logging for diagnosis
    console.error(`[actions-dispatch] ${workflow} threw:`, err);
    return false;
  }
}
