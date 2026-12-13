/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const root = path.join(__dirname, "..");

test("console navigation points only to existing pages", () => {
  const shell = fs.readFileSync(path.join(root, "components/shell/ConsoleShell.tsx"), "utf8");
  const navBlock = shell.match(/const CONSOLE_NAV:[\s\S]*?= \[([\s\S]*?)\];/);
  assert.ok(navBlock, "CONSOLE_NAV must be declared in ConsoleShell");

  const entries = [...navBlock[1].matchAll(/\["([^"]+)",\s*"([^"]+)"\]/g)];
  assert.ok(entries.length > 0, "CONSOLE_NAV must contain destinations");
  for (const [, href] of entries) {
    assert.ok(href.startsWith("/"), `${href} must be a route, not an anchor`);
    const routePath = href.split("/").filter(Boolean).join("/");
    assert.ok(
      fs.existsSync(path.join(root, "app", routePath, "page.tsx")),
      `${href} must have an App Router page`,
    );
  }
  // #242: Home is /hq (where the activity feed lives); no fake Activity page.
  assert.ok(entries.some(([, href, label]) => href === "/hq" && label === "Home"));
  assert.ok(!entries.some(([, , label]) => label === "Activity"));
});

test("every /hq page gets the one shell and renders no header of its own (#242)", () => {
  const layout = fs.readFileSync(path.join(root, "app/hq/layout.tsx"), "utf8");
  assert.match(layout, /<ConsoleShell /);
  const pages = [];
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) walk(full);
      else if (e.name === "page.tsx") pages.push(full);
    }
  };
  walk(path.join(root, "app/hq"));
  assert.ok(pages.length >= 10);
  for (const page of pages) {
    const src = fs.readFileSync(page, "utf8");
    assert.doesNotMatch(src, /<header\b/, `${path.relative(root, page)} renders its own header`);
    assert.doesNotMatch(src, /⌬ minions/, `${path.relative(root, page)} renders its own logo`);
  }
});

test("/hq/jobs reaches the jobs list instead of 404ing (#242)", () => {
  const jobs = fs.readFileSync(path.join(root, "app/hq/jobs/page.tsx"), "utf8");
  assert.match(jobs, /redirect\("\/hq\/crew#jobs"\)/);
  const panel = fs.readFileSync(path.join(root, "components/crew/JobsPanel.tsx"), "utf8");
  assert.match(panel, /id="jobs"/);
});

test("Crew empty state directs tenant-wide pod users to Activity", () => {
  const crewBoard = fs.readFileSync(
    path.join(root, "components/crew/CrewBoard.tsx"),
    "utf8",
  );
  assert.match(crewBoard, /Project-level crew details are not available here yet/);
  assert.match(crewBoard, /<Link href="\/hq"/);
  assert.doesNotMatch(crewBoard, /No projects with a crew yet/);
});
