/* eslint-disable @typescript-eslint/no-require-imports */
// Build stamp (One Source of Truth PR 1): every /hq page must name the
// build that served it — commit, build time, environment — so divergent
// loads can be told apart at a glance. The commit comes from Vercel's
// VERCEL_GIT_COMMIT_SHA; the build time is captured in next.config.ts
// (Vercel exposes no build-time env var at runtime) and rendered by the
// BuildStamp footer in the HQ layout.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const read = (rel) => fs.readFileSync(path.join(__dirname, "..", rel), "utf8");

test("build-info reads the Vercel commit and the captured build time", () => {
  const info = read("lib/build-info.ts");
  assert.match(info, /VERCEL_GIT_COMMIT_SHA/);
  assert.match(info, /MINIONS_BUILD_TIME/);
  assert.match(info, /export function buildStampLabel/);
});

test("next.config captures the build time and commit at build time", () => {
  const config = read("next.config.ts");
  assert.match(config, /MINIONS_BUILD_TIME:\s*new Date\(\)\.toISOString\(\)/);
  assert.match(config, /MINIONS_BUILD_COMMIT:\s*process\.env\.VERCEL_GIT_COMMIT_SHA/);
});

test("the HQ layout renders the BuildStamp footer on every console page", () => {
  const layout = read("app/hq/layout.tsx");
  assert.match(layout, /import \{ BuildStamp \} from "@\/components\/shell\/BuildStamp"/);
  assert.match(layout, /<BuildStamp \/>/);
});

test("BuildStamp renders the label from build-info", () => {
  const stamp = read("components/shell/BuildStamp.tsx");
  assert.match(stamp, /buildStampLabel\(info\)/);
  assert.match(stamp, /<footer/);
});
