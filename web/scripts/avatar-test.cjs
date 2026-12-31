/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 3 item 4 (revised): deterministic per-agent PORTRAITS. The
// mapping is a pure function of the seed — these tests pin determinism
// (same agent, same person on every surface), the named cast (Kira is
// not Milo, and neither changes face between projects), the pool
// fallback for everyone else, and that every referenced portrait is a
// real local photo (JPEG payload in an SVG wrapper) — no external
// assets, no drawn faces.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

const avatar = load("lib/avatar.ts");
const PUBLIC_DIR = path.join(__dirname, "..", "public");

test("the same seed always yields the same portrait", () => {
  assert.equal(avatar.portraitForSeed("kira"), avatar.portraitForSeed("kira"));
  assert.equal(
    avatar.portraitForSeed("product_owner@hello-minions"),
    avatar.portraitForSeed("product_owner@hello-minions")
  );
  assert.equal(avatar.portraitForSeed("legal@demo"), avatar.portraitForSeed("legal@demo"));
});

test("named regulars get their own cast portrait, on any project", () => {
  const regulars = {
    product_owner: "/avatars/cast-product-owner.svg",
    principal_engineer: "/avatars/cast-principal-engineer.svg",
    devops: "/avatars/cast-devops.svg",
    manager: "/avatars/cast-manager.svg",
    engineer: "/avatars/cast-engineer.svg",
    tech_team_lead: "/avatars/cast-tech-lead.svg",
    planning: "/avatars/cast-planning.svg",
    ceo: "/avatars/cast-ceo.svg",
  };
  for (const [role, file] of Object.entries(regulars)) {
    assert.equal(avatar.portraitForSeed(`${role}@hello-minions`), file, role);
    assert.equal(avatar.portraitForSeed(`${role}@other-project`), file, `${role} elsewhere`);
    assert.equal(avatar.portraitForSeed(role), file, `${role} bare`);
  }
  // Eight regulars, eight different people.
  assert.equal(new Set(Object.values(regulars)).size, 8);
});

test("display names resolve to the same person as their role", () => {
  assert.equal(avatar.portraitForSeed("Kira"), avatar.portraitForSeed("principal_engineer@x"));
  assert.equal(avatar.portraitForSeed("Milo"), avatar.portraitForSeed("devops@x"));
  assert.equal(avatar.portraitForSeed("Vera"), avatar.portraitForSeed("product_owner@x"));
});

test("everyone else draws a stable portrait from the pool", () => {
  const pool = new Set(avatar.AVATAR_POOL);
  assert.equal(pool.size, avatar.AVATAR_POOL.length, "pool portraits are distinct files");
  const used = new Set();
  for (let i = 0; i < 60; i += 1) {
    const p = avatar.portraitForSeed(`role_${i}@hello-minions`);
    assert.ok(pool.has(p), `role_${i} mapped outside the pool: ${p}`);
    used.add(p);
  }
  assert.ok(used.size >= 6, `pool hash spread too thin: ${used.size} of ${pool.size} used`);
  // Identity is per role, not per project: the same role keeps its face.
  assert.equal(avatar.portraitForSeed("legal@a"), avatar.portraitForSeed("legal@b"));
});

test("every referenced portrait is a real local photo asset", () => {
  const files = new Set([...Object.values(avatar.AVATAR_CAST), ...avatar.AVATAR_POOL]);
  assert.ok(files.size >= 16, "cast + pool should hold at least 16 portraits");
  for (const file of files) {
    assert.ok(file.startsWith("/avatars/"), `${file} is not a local avatar asset`);
    assert.ok(!file.includes("http"), `${file} references an external asset`);
    const disk = path.join(PUBLIC_DIR, file);
    assert.ok(fs.existsSync(disk), `${file} missing from public/`);
    // Assets are JPEG photos in a thin SVG wrapper (see lib/avatar.ts):
    // the wrapper is text, the payload must decode to a real JPEG.
    const text = fs.readFileSync(disk, "utf8");
    assert.ok(text.startsWith("<svg"), `${file} is not an SVG wrapper`);
    const match = text.match(/data:image\/jpeg;base64,([A-Za-z0-9+/=]+)/);
    assert.ok(match, `${file} carries no embedded JPEG photo`);
    const bytes = Buffer.from(match[1], "base64");
    assert.ok(bytes.length > 2000, `${file} photo looks empty (${bytes.length} bytes)`);
    assert.equal(bytes[0], 0xff, `${file} payload is not a JPEG`);
    assert.equal(bytes[1], 0xd8, `${file} payload is not a JPEG`);
  }
});

test("only an empty seed has no portrait", () => {
  assert.equal(avatar.portraitForSeed(""), null);
  assert.equal(avatar.portraitForSeed("   "), null);
  assert.equal(avatar.portraitForSeed(null), null);
  assert.equal(avatar.portraitForSeed(undefined), null);
  assert.notEqual(avatar.portraitForSeed("x"), null);
});

test("neutralAvatarSvg is a standalone disc with no drawn face", () => {
  const svg = avatar.neutralAvatarSvg("legal", 160);
  assert.ok(svg.startsWith("<svg"));
  assert.ok(svg.includes('viewBox="0 0 100 100"'));
  assert.ok(svg.includes('width="160"'));
  assert.ok(svg.endsWith("</svg>"));
  assert.ok(!svg.includes("avatar-eye") && !svg.includes("avatar-face"));
  assert.equal(svg, avatar.neutralAvatarSvg("legal", 160), "deterministic");
});

test("initialsFor takes up to two word initials", () => {
  assert.equal(avatar.initialsFor("Kira"), "K");
  assert.equal(avatar.initialsFor("Milo Park"), "MP");
  assert.equal(avatar.initialsFor("  vera  "), "V");
  assert.equal(avatar.initialsFor(""), "");
  assert.equal(avatar.initialsFor(null), "");
  assert.equal(avatar.initialsFor(undefined), "");
});
