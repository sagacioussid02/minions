/* eslint-disable @typescript-eslint/no-require-imports */
// Owner review (Dec 10): the Crew tab's "Ask the crew" box looked frozen. Its
// worker isn't in this deployment (#183), so the form is gone, not disabled.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

test("no dead request form on the Crew tab", () => {
  const panel = read("components/requests/RequestsPanel.tsx");
  assert.doesNotMatch(panel, /<textarea|<form|<input|disabled/);
  assert.doesNotMatch(panel, /Ask the crew/);
  assert.match(panel, /if \(mine\.length === 0\) return null;/);
  assert.match(panel, /Past requests/);
});

test("the API still refuses new requests while the worker is away", () => {
  assert.match(read("app/api/requests/route.ts"), /not present in this deployment/);
});
