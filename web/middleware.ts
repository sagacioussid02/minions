import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextMiddleware } from "next/server";
import { clerkKeysPresent } from "@/lib/clerk-config";
import { PREVIEW_COOKIE_NAME, previewWriteBlock } from "@/lib/preview";

// Public routes: the marketing landing, the zero-signup demo, Clerk's own
// auth pages, and the inbound webhook endpoints (Clerk/GitHub/billing
// webhooks are called by those platforms, not by a signed-in browser, so
// they must never be gated). Everything else requires a Clerk session.
const isPublicRoute = createRouteMatcher([
  "/",
  // Zero-signup demo console (sample data only; the page itself renders a
  // "demo is off" notice when demo mode is disabled — see lib/demo.ts).
  "/demo(.*)",
  "/sign-in(.*)",
  "/sign-up(.*)",
  "/api/clerk-webhook",
  "/api/github-webhook",
  "/api/billing-webhook",
]);

const isApiRoute = createRouteMatcher(["/api(.*)"]);

const withClerk = clerkMiddleware(async (auth, req) => {
  if (isPublicRoute(req)) return;

  // "View as tenant" is read-only (#287): while a preview cookie is
  // present, every mutating API call is rejected here, at the single
  // entry point for all /api routes (the app has no server actions, so
  // this is total). The preview control route itself stays reachable so
  // the operator can switch or exit. Whether the cookie is *honoured*
  // for reads is decided per request in lib/tenant.ts (founder only).
  if (
    previewWriteBlock({
      method: req.method,
      pathname: req.nextUrl.pathname,
      previewCookie: req.cookies.get(PREVIEW_COOKIE_NAME)?.value,
    })
  ) {
    return NextResponse.json(
      {
        error: "preview_read_only",
        message:
          "You are viewing HQ as a tenant — this preview is read-only. Exit preview to make changes.",
      },
      { status: 403 },
    );
  }

  const { userId, redirectToSignIn } = await auth();
  if (!userId) {
    // API callers get a clean 401; browsers get a redirect to sign-in.
    if (isApiRoute(req)) {
      return NextResponse.json({ error: "unauthorized" }, { status: 401 });
    }
    return redirectToSignIn();
  }
});

const middleware: NextMiddleware = (req, event) => {
  if (clerkKeysPresent()) return withClerk(req, event);

  // Without Clerk the only app surface is the exact, already-public sample
  // page. Never let this state reach authenticated pages or API handlers.
  if (
    req.nextUrl.pathname === "/demo" &&
    (req.method === "GET" || req.method === "HEAD")
  ) {
    return NextResponse.next();
  }

  return NextResponse.json(
    {
      error: "clerk_not_configured",
      message: "Configure both Clerk keys to use Minions HQ, or visit /demo for sample data.",
    },
    { status: 503 },
  );
};

export default middleware;

export const config = {
  matcher: [
    // Clerk's canonical matcher: skip ALL Next internals (_next/*) and
    // static files, otherwise the client's RSC/runtime requests get gated
    // and redirected to /sign-in, which breaks hydration. Run everywhere
    // else.
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpg|jpeg|gif|png|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    // Always run for API routes.
    "/(api|trpc)(.*)",
  ],
};
