import { redirect } from "next/navigation";
import { PreviewButton } from "@/components/admin/PreviewButton";
import { previewTenantLabel } from "@/lib/preview";
import {
  getPreviewState,
  getSessionTenant,
  listTenantsForPreview,
} from "@/lib/tenant";

export const dynamic = "force-dynamic";
export const metadata = { title: "Tenant preview" };

/**
 * The operator's tenant picker (#287): every tenant, one click into a
 * read-only preview of their HQ exactly as they see it. Founder-only —
 * the layout gates /admin, and this page checks the *session* tenant
 * itself like every other operator page. (While a preview is active the
 * admin layout redirects here to /hq; exit via the banner first.)
 */
export default async function TenantPreviewPage() {
  const session = await getSessionTenant();
  if (!session.founder) redirect("/hq");
  const preview = await getPreviewState();
  const tenants = await listTenantsForPreview();

  return (
    <main className="min-h-screen bg-[var(--bg-canvas)] p-6">
      <div className="mx-auto max-w-5xl space-y-6">
        <header>
          <h1 className="text-lg font-semibold text-[var(--text-primary)]">
            Tenant preview
          </h1>
          <p className="text-sm text-[var(--text-muted)]">
            See HQ exactly as a tenant sees it. The preview is read-only:
            every change is blocked while it is active, and the tenant never
            sees the preview banner.
          </p>
        </header>

        {tenants.length === 0 ? (
          <p className="text-sm text-[var(--text-muted)]">
            No tenants yet — a tenant appears here once someone signs up and
            finishes onboarding.
          </p>
        ) : (
          <ul className="divide-y divide-[var(--line)] rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)]">
            {tenants.map((t) => {
              const label = previewTenantLabel(t);
              const isCurrent = preview?.target.tenant_id === t.tenant_id;
              return (
                <li
                  key={t.tenant_id}
                  className="flex items-center gap-3 px-4 py-3 text-sm"
                >
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-[var(--text-primary)]">
                      {label}
                    </span>
                    <span className="block truncate text-xs text-[var(--text-muted)]">
                      {t.plan} · {t.project_count}{" "}
                      {t.project_count === 1 ? "project" : "projects"} ·{" "}
                      {t.tenant_id}
                    </span>
                  </span>
                  <span className="flex-1" />
                  {isCurrent ? (
                    <span className="shrink-0 rounded bg-[var(--state-warn)]/15 px-2 py-0.5 text-xs font-medium text-[var(--state-warn)]">
                      Previewing now
                    </span>
                  ) : (
                    <PreviewButton tenantId={t.tenant_id} />
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </main>
  );
}
