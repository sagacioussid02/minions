/**
 * "View as tenant" — the pure decision logic (#287 follow-on).
 *
 * The operator (founder) can preview HQ exactly as one of their tenants
 * sees it. The preview target travels in an httpOnly cookie, but the
 * cookie is only a *hint*: every server read re-validates it against the
 * real Clerk session (founder role + target exists) before honouring it,
 * and the middleware blocks every mutating API call made while the
 * cookie is present. This module is deliberately import-free so the
 * middleware (edge runtime) and the .cjs test harness can both load the
 * exact functions the server uses — no parallel reimplementation.
 */

export const PREVIEW_COOKIE_NAME = "minions_preview_tenant";

/** The one API route allowed to mutate while a preview cookie is set:
 *  entering, switching and exiting preview are operator-session controls,
 *  never tenant writes. */
export const PREVIEW_CONTROL_PATH = "/api/admin/preview";

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export type PreviewTenantLike = {
  tenant_id: string;
  founder: boolean;
};

/**
 * Decide whether a preview is active, and for whom. Returns the target
 * tenant to render as, or null when there is no preview:
 *  - the real session tenant is not the founder → null (a non-operator's
 *    cookie — set by hand or left over — is ignored, never honoured);
 *  - no cookie / no such tenant → null;
 *  - the target is the founder's own tenant → null (previewing yourself
 *    is just your normal view).
 */
export function resolvePreviewTenant<T extends PreviewTenantLike>(
  sessionTenant: T,
  cookieTenantId: string | null | undefined,
  targetTenant: T | null | undefined,
): T | null {
  if (!sessionTenant.founder) return null;
  if (!cookieTenantId) return null;
  if (!targetTenant) return null;
  if (targetTenant.tenant_id !== cookieTenantId) return null;
  if (targetTenant.tenant_id === sessionTenant.tenant_id) return null;
  return targetTenant;
}

/**
 * The middleware write block: while a preview cookie is present, every
 * mutating /api request is rejected — except the preview control route
 * itself. Keyed on cookie *presence* (fail closed): the middleware cannot
 * resolve roles, so anyone carrying the cookie gets read-only API access;
 * the read side separately refuses to honour the cookie for non-founders.
 */
export function previewWriteBlock(input: {
  method: string;
  pathname: string;
  previewCookie: string | null | undefined;
}): boolean {
  if (!input.previewCookie) return false;
  if (!MUTATING_METHODS.has(input.method.toUpperCase())) return false;
  if (!input.pathname.startsWith("/api/")) return false;
  if (input.pathname === PREVIEW_CONTROL_PATH) return false;
  return true;
}

/** Human label for a tenant in the picker and the preview banner: the
 *  tenant's project names when they have any, else a short id form. */
export function previewTenantLabel(input: {
  tenant_id: string;
  project_names?: string[] | null;
}): string {
  const names = (input.project_names ?? []).filter((n) => n && n.trim());
  if (names.length > 0) return names.join(", ");
  return `Tenant ${input.tenant_id.slice(0, 8)}`;
}
