/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #235: /hq/pods 404'd (same family as /hq/activity and
// /hq/projects/<slug>), and MEETINGS must render formatted content in the
// standard console layout — never raw JSON.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const root = path.join(__dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

test("guessed console URLs redirect instead of 404ing (#235)", () => {
  assert.match(read("app/hq/pods/page.tsx"), /redirect\("\/hq#pods"\)/);
  assert.match(read("app/hq/activity/page.tsx"), /redirect\("\/hq"\)/);
  // project-direction A3: the project page is real now; an unknown name gets
  // a "No project found" page, not a 404.
  assert.match(read("app/hq/projects/[slug]/page.tsx"), /No project found/);
  // Found by this audit: the stage transcript breadcrumb links /hq/stage.
  assert.match(read("app/hq/stage/page.tsx"), /redirect\("\/hq\/meetings"\)/);
});

test("the pods redirect target exists on Home (#235)", () => {
  assert.match(read("components/floor/Floor.tsx"), /id="pods"/);
});

test("every literal /hq link in the console resolves to a page (#235)", () => {
  const pages = new Set();
  const walk = (dir, prefix) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) walk(full, `${prefix}/${e.name}`);
      else if (e.name === "page.tsx") pages.add(prefix || "/hq");
    }
  };
  walk(path.join(root, "app/hq"), "/hq");

  const sources = [];
  const collect = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) collect(full);
      else if (/\.tsx?$/.test(e.name)) sources.push(full);
    }
  };
  collect(path.join(root, "app"));
  collect(path.join(root, "components"));

  const dead = [];
  for (const file of sources) {
    const src = fs.readFileSync(file, "utf8");
    for (const m of src.matchAll(/["'`](\/hq(?:\/[a-z0-9-]+)?)["'`#]/g)) {
      const href = m[1];
      if (!pages.has(href)) dead.push(`${path.relative(root, file)} -> ${href}`);
    }
  }
  assert.deepEqual(dead, []);
});

test("MEETINGS renders formatted entries, not raw JSON (#235)", () => {
  const list = read("components/meetings/MeetingsList.tsx");
  // Latest turn goes through the JSON-aware humanizer, and the list never
  // dumps a payload with JSON.stringify.
  assert.match(list, /humanize\(meeting\.latest_turn\.content_full \|\| meeting\.latest_turn\.content_preview\)/);
  assert.doesNotMatch(list, /JSON\.stringify/);
  const page = read("app/hq/meetings/page.tsx");
  assert.match(page, /<MeetingsList/);
  assert.doesNotMatch(page, /JSON\.stringify/);
});
