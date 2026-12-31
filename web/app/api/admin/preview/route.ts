import { NextRequest, NextResponse } from "next/server";
import { cookies } from "next/headers";
import { PREVIEW_COOKIE_NAME, previewTenantLabel } from "@/lib/preview";
import {
  getPreviewState,
  getSessionTenant,
  getTenantById,
  listTenantsForPreview,
} from "@/lib/tenant";

export const dynamic = "force-dynamic";

/**
 * "View as tenant" control (#287): the operator (founder) enters, switches
 * and exits a read-only preview of a tenant's HQ. This route is the ONLY
 * writer of the preview cookie, and it checks the *session* tenant — the
 * real Clerk identity — never the previewed one, so being in a preview
 * can't be used to start another one as someone else. The middleware
 * exempts this path from the preview write block; every other mutating
 * /api route is rejected while the cookie is present.
 */

const COOKIE_OPTIONS = {
  httpOnly: true,
  sameSite: "lax" as const,
  path: "/",
  secure: process.env.NODE_ENV === "production",
  maxAge: 60 * 60 * 8, // a working session, not a permanent switch
};

export async function GET() {
  const session = await getSessionTenant();
  if (!session.founder) {
    return NextResponse.json({ active: false }, { status: 403 });
  }
  const preview = await getPreviewState();
  if (!preview) return NextResponse.json({ active: false });
  const listings = await listTenantsForPreview();
  const listing = listings.find((t) => t.tenant_id === preview.target.tenant_id);
  return NextResponse.json({
    active: true,
    tenant_id: preview.target.tenant_id,
    label: previewTenantLabel({
      tenant_id: preview.target.tenant_id,
      project_names: listing?.project_names,
    }),
  });
}

export async function POST(req: NextRequest) {
  const session = await getSessionTenant();
  if (!session.founder) {
    return NextResponse.json(
      { error: "only the operator can preview a tenant" },
      { status: 403 },
    );
  }
  let body: { tenant_id?: unknown } = {};
  try {
    body = await req.json();
  } catch {
    /* handled by the tenant_id check below */
  }
  const tenantId = typeof body.tenant_id === "string" ? body.tenant_id : "";
  if (!tenantId) {
    return NextResponse.json({ error: "tenant_id is required" }, { status: 400 });
  }
  if (tenantId === session.tenant_id) {
    return NextResponse.json(
      { error: "that is your own tenant — you are already seeing it" },
      { status: 400 },
    );
  }
  const target = await getTenantById(tenantId);
  if (!target || target.founder) {
    return NextResponse.json({ error: "tenant not found" }, { status: 404 });
  }
  (await cookies()).set(PREVIEW_COOKIE_NAME, target.tenant_id, COOKIE_OPTIONS);
  return NextResponse.json({ ok: true, tenant_id: target.tenant_id });
}

export async function DELETE() {
  // Clearing the cookie is always safe — any signed-in user may exit a
  // preview (or shed a stale/forged cookie). No founder check by design.
  (await cookies()).set(PREVIEW_COOKIE_NAME, "", { ...COOKIE_OPTIONS, maxAge: 0 });
  return NextResponse.json({ ok: true });
}
