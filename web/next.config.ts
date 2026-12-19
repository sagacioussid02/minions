import path from "node:path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  env: {
    // Build stamp (One Source of Truth PR 1): captured here, at build
    // time, and inlined into the bundle — Vercel exposes the commit SHA
    // at runtime but no build timestamp. lib/build-info.ts renders it in
    // the HQ footer so every page names the build that served it.
    MINIONS_BUILD_TIME: new Date().toISOString(),
    MINIONS_BUILD_COMMIT: process.env.VERCEL_GIT_COMMIT_SHA ?? "",
  },
  turbopack: {
    // Without this, Turbopack's workspace-root auto-detection can walk up
    // past this project and pick an unrelated pnpm-workspace.yaml elsewhere
    // on the machine (e.g. in the user's home directory), which corrupts
    // output-file-tracing and produces an empty/broken Vercel build output.
    root: path.join(__dirname),
  },
};

export default nextConfig;
