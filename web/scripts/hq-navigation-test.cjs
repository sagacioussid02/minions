/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const root = path.join(__dirname, "..");

test("console navigation points only to existing pages", () => {
  const sidebar = fs.readFileSync(
    path.join(root, "components/sidebar/Sidebar.tsx"),
    "utf8",
  );
  const navBlock = sidebar.match(/const NAV_ITEMS:[\s\S]*?= \[([\s\S]*?)\];/);
  assert.ok(navBlock, "NAV_ITEMS must be declared in Sidebar");

  const entries = [...navBlock[1].matchAll(/\["([^"]+)",\s*"([^"]+)"\]/g)];
  assert.ok(entries.length > 0, "NAV_ITEMS must contain destinations");
  for (const [, href] of entries) {
    assert.ok(href.startsWith("/"), `${href} must be a route, not an anchor`);
    const routePath = href.split("/").filter(Boolean).join("/");
    assert.ok(
      fs.existsSync(path.join(root, "app", routePath, "page.tsx")),
      `${href} must have an App Router page`,
    );
  }
  assert.ok(
    entries.some(([, href, label]) => href === "/hq" && label === "Activity"),
    "Activity must link to the working HQ activity page",
  );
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
