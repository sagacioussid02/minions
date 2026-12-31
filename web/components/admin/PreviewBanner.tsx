import { previewTenantLabel } from "@/lib/preview";
import { getPreviewState, listTenantsForPreview } from "@/lib/tenant";
import { PreviewExitButton } from "./PreviewExitButton";

/**
 * The persistent "Viewing as …" banner (#287): rendered from the root
 * layout so it sits above every page while the operator previews a
 * tenant — including pages whose own layout redirected (e.g. /admin,
 * which a tenant can't see) — with an Exit that always works. Renders
 * nothing when no preview is active; getPreviewState is null-safe for
 * signed-out requests, so public pages pay nothing.
 */
export async function PreviewBanner() {
  const preview = await getPreviewState();
  if (!preview) return null;
  const listings = await listTenantsForPreview();
  const listing = listings.find((t) => t.tenant_id === preview.target.tenant_id);
  const label = previewTenantLabel({
    tenant_id: preview.target.tenant_id,
    project_names: listing?.project_names,
  });
  return (
    <div
      role="status"
      aria-label="Tenant preview"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-[var(--state-warn)]/40 bg-[var(--state-warn)]/10 px-5 py-2 text-sm"
    >
      <span className="font-mono text-xs font-semibold uppercase tracking-wider text-[var(--state-warn)]">
        Viewing as tenant
      </span>
      <span className="min-w-0 truncate text-[var(--text-primary)]">{label}</span>
      <span className="text-xs text-[var(--text-muted)]">
        Read-only preview — changes are blocked. The tenant does not see this
        banner.
      </span>
      <span className="flex-1" />
      <PreviewExitButton />
    </div>
  );
}
