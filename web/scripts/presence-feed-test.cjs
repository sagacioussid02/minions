/* eslint-disable @typescript-eslint/no-require-imports */
// #797 r4 (Dot r3 HOLD): the presence overlay had no freshness model.
// A patch the SSE feed received before a run started — still held
// across a reconnect — overwrote the newer polled "running" row,
// erased its live_run, and the bench offered the working member as a
// loan. The fence itself is unit-tested in lively-home-test.cjs
// (applyPresenceOverlay's polledAtMs argument); this file pins the
// feed's half of the contract: every patch is stamped with its
// receipt time, and a transport error clears the overlay outright so
// nothing stale survives a reconnect — the reconnect's init frame
// repopulates the map from current state.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const feed = fs.readFileSync(
  path.join(__dirname, "../lib/presence/use-presence-feed.ts"),
  "utf8",
);
const lively = fs.readFileSync(path.join(__dirname, "../lib/lively-home.ts"), "utf8");

test("the feed stamps every patch with its receipt time", () => {
  assert.ok(
    feed.includes("in_flight: a.in_flight, observedAt"),
    "pick() stamps observedAt onto every patch it builds",
  );
  assert.ok(
    feed.includes("const observedAt = Date.now();"),
    "init and update frames stamp at receipt",
  );
  assert.ok(
    lively.includes("observedAt?: number"),
    "PresencePatch carries the stamp the fence reads",
  );
});

test("a transport error clears the overlay instead of letting it linger", () => {
  const errorCase = feed.slice(feed.indexOf('case "transport_error":'));
  assert.ok(
    errorCase.includes("byId: new Map()"),
    "the transport_error case drops every held patch",
  );
  assert.ok(
    feed.includes("byId: Map<string, PresencePatch>"),
    "the feed's map carries stamped PresencePatch values",
  );
});

test("every surface fences the overlay with its poll's fetch time", () => {
  for (const [file, call] of [
    ["components/home/PresenceStrip.tsx", "applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt)"],
    ["components/roster/RosterGrid.tsx", "applyPresenceOverlay(data, presence.byId, dataUpdatedAt)"],
    ["components/floor/Floor.tsx", "applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt)"],
  ]) {
    const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
    assert.ok(source.includes(call), `${file} passes dataUpdatedAt to the overlay merge`);
    assert.ok(source.includes("dataUpdatedAt"), `${file} reads dataUpdatedAt from its query`);
  }
});
