import assert from "node:assert/strict";

// Run against a local Next server with neither Clerk key configured.
const port = Number(process.argv[2] ?? 3000);
const mode = process.argv[3] ?? "on";
assert.ok(Number.isInteger(port) && port > 0 && port < 65536, "Expected a local port");
assert.ok(mode === "on" || mode === "off", "Expected demo mode on or off");

const get = (path, method = "GET") =>
  fetch(`http://127.0.0.1:${port}${path}`, {
    method,
    redirect: "manual",
    signal: AbortSignal.timeout(30_000),
  });

const demo = await get("/demo");
assert.equal(demo.status, 200, "The sample entry point should render without Clerk");
const html = await demo.text();

if (mode === "on") {
  assert.match(html, /Acme Widgets/);
  assert.match(html, /Demo · sample data/);
  assert.match(html, /<button[^>]+disabled=""[^>]*>Approve plan<\/button>/);
} else {
  assert.match(html, /Demo mode is off/);
  assert.doesNotMatch(html, /Acme Widgets/);
}
assert.doesNotMatch(html, /href="\/sign-up"/, "Do not link to unconfigured sign-up");

for (const [method, path] of [
  ["GET", "/hq"],
  ["GET", "/onboard"],
  ["GET", "/api/onboard/repos"],
  ["POST", "/api/onboard/complete"],
]) {
  const response = await get(path, method);
  assert.equal(response.status, 503, `${method} ${path} should fail closed without Clerk`);
  assert.equal((await response.json()).error, "clerk_not_configured");
}

console.log(`Demo smoke passed (sample data ${mode}; live routes unavailable without Clerk).`);
