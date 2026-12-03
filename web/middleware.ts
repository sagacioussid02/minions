import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse } from "next/server";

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

export default clerkMiddleware(async (auth, req) => {
  if (isPublicRoute(req)) return;

  const { userId, redirectToSignIn } = await auth();
  if (!userId) {
    // API callers get a clean 401; browsers get a redirect to sign-in.
    if (isApiRoute(req)) {
      return NextResponse.json({ error: "unauthorized" }, { status: 401 });
    }
    return redirectToSignIn();
  }
});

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
