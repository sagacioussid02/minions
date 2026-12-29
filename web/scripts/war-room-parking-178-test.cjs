process.env.TZ = "America/Denver"; // pin the zone: display formats are viewer-local
/* eslint-disable @typescript-eslint/no-require-imports */
// Issue #178 chunk 4: the parking lot. P2 work filed under a war room waits
// while it is live and is listed on the Crew page once it ends.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");

function load(file, imports = {}) {
  const compiled = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    Date,
    process: { env: {} },
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const wr = load("lib/war-room.ts");
const lotView = load("components/war-room/ParkingLot.tsx", { "@/lib/war-room": wr, "@/components/time/LocalTime": load("components/time/LocalTime.tsx", { "@/lib/time-format": load("lib/time-format.ts") }) });

// A fake tagged-template db: answers each query in turn and records its text.
function fakeDb(answers) {
  const seen = [];
  const db = (strings, ...values) => {
    seen.push({ text: strings.join("?"), values });
    return Promise.resolve(answers.shift() ?? []);
  };
  return { db, seen };
}

const ROOM = { id: "room-1", project: "demo-site", outcome: "Checkout works on mobile", ended_at: "2026-12-12T10:00:00Z" };

test("the parking lot lists the ended room's P2 work, tenant-scoped", async () => {
  const items = [
    { id: "t1", title: "Tidy the lint config", status: "queued", pr_url: null },
    { id: "t2", title: "Rename helpers", status: "review", pr_url: "https://example.test/pr/4" },
  ];
  const { db, seen } = fakeDb([[ROOM], items]);
  const lot = await wr.getParkingLot(db, "tenant-a");
  assert.equal(lot.project, "demo-site");
  assert.equal(lot.items.length, 2);
  assert.equal(seen.length, 2);
  for (const q of seen) {
    assert.match(q.text, /tenant_id = \?/);
    assert.equal(q.values[0], "tenant-a");
  }
  assert.match(seen[0].text, /status = 'ended' OR ends_at <= NOW\(\)/);
  assert.match(seen[1].text, /war_room_priority' = 'p2'/);
  assert.deepEqual(seen[1].values, ["tenant-a", "room-1"]);
});

test("no ended room, or nothing parked, shows no parking lot", async () => {
  assert.equal(await wr.getParkingLot(fakeDb([[]]).db, "t"), null);
  assert.equal(await wr.getParkingLot(fakeDb([[ROOM], []]).db, "t"), null);
});

test("the list says what was set aside and where each item stands", () => {
  const html = renderToStaticMarkup(
    React.createElement(lotView.ParkingLot, {
      lot: {
        ...ROOM,
        items: [
          { id: "t1", title: "Tidy the lint config", status: "queued", pr_url: null },
          { id: "t2", title: "Rename helpers", status: "review", pr_url: "https://example.test/pr/4" },
        ],
      },
    }),
  );
  assert.match(html, /Parking lot/);
  assert.match(html, /demo-site/);
  assert.match(html, /Checkout works on mobile/);
  assert.match(html, /Tidy the lint config/);
  assert.match(html, /next up/);
  assert.match(html, /href="https:\/\/example.test\/pr\/4"[^>]*>PR open/);
});

test("parked statuses read as plain words", () => {
  assert.equal(wr.parkedStatusLabel("in_progress"), "in progress");
  assert.equal(wr.parkedStatusLabel("done"), "done");
  assert.equal(wr.parkedStatusLabel("unassigned"), "next up");
});
