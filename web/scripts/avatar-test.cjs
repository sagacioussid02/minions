/* eslint-disable @typescript-eslint/no-require-imports */
// #347 Phase 3 item 4: deterministic per-agent avatars. The spec is a pure
// function of the seed — these tests pin determinism (same agent, same face
// on every surface), distinctness (Kira is not Milo), the circle safe zone
// (no shape nears the crop's edge), and the no-external-assets rule.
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

test("the same seed always yields the same spec", () => {
  assert.deepEqual(avatar.avatarSpec("kira"), avatar.avatarSpec("kira"));
  assert.deepEqual(
    avatar.avatarSpec("product_owner@hello-minions"),
    avatar.avatarSpec("product_owner@hello-minions")
  );
});

test("spec fields stay inside their declared ranges", () => {
  for (const seed of ["kira", "milo", "ceo", "qa", "engineer@hello-minions", "x"]) {
    const spec = avatar.avatarSpec(seed);
    for (const stop of spec.bg) assert.match(stop, /^[0-9a-f]{6}$/);
    assert.match(spec.face, /^#[0-9a-f]{6}$/);
    assert.match(spec.feature, /^#[0-9a-f]{6}$/);
    assert.ok(["bot", "round", "visor"].includes(spec.faceStyle));
    assert.ok(["dots", "happy"].includes(spec.eyeStyle));
    assert.ok(["antenna", "ears", "tuft", "none"].includes(spec.motif));
    assert.ok(spec.blinkDelayMs <= 0 && spec.blinkDelayMs >= -4600);
  }
});

test("different agents get visibly different faces", () => {
  const seeds = ["kira", "milo", "vera", "ceo", "qa", "devops", "planning", "legal"];
  const faces = new Set(
    seeds.map((s) => {
      const spec = avatar.avatarSpec(s);
      return [spec.bg.join("/"), spec.faceStyle, spec.motif, spec.feature].join("|");
    })
  );
  // Eight agents, at most a couple of collisions across four dimensions.
  assert.ok(faces.size >= 6, `only ${faces.size} distinct faces for ${seeds.length} agents`);
  const kira = avatar.avatarSpec("kira");
  const milo = avatar.avatarSpec("milo");
  assert.notDeepEqual(
    [kira.bg, kira.faceStyle, kira.motif],
    [milo.bg, milo.faceStyle, milo.motif]
  );
});

test("every face style renders a blinking pair of eyes inside the safe zone", () => {
  const byStyle = {};
  for (let i = 0; i < 400 && Object.keys(byStyle).length < 3; i += 1) {
    const spec = avatar.avatarSpec(`agent-${i}`);
    if (!byStyle[spec.faceStyle]) byStyle[spec.faceStyle] = spec;
  }
  assert.deepEqual(Object.keys(byStyle).sort(), ["bot", "round", "visor"]);
  for (const spec of Object.values(byStyle)) {
    const markup = avatar.avatarFaceMarkup(spec);
    assert.ok(markup.includes('class="avatar-face"'), "head group carries the bob class");
    assert.equal(
      (markup.match(/class="avatar-eye"/g) ?? []).length,
      2,
      "exactly two blinking eyes"
    );
    assert.ok(!markup.includes("http"), "no external references in the markup");
    assert.ok(!markup.includes("url("), "no paint-server references in the markup");
    // Circle safe zone: every positioned shape stays well inside the disc.
    for (const m of markup.matchAll(/\s(?:cx|x|x1|x2)="([\d.]+)"/g)) {
      const v = Number(m[1]);
      assert.ok(v >= 12 && v <= 88, `x=${v} nears the crop edge`);
    }
    for (const m of markup.matchAll(/\s(?:cy|y|y1|y2)="([\d.]+)"/g)) {
      const v = Number(m[1]);
      assert.ok(v >= 10 && v <= 90, `y=${v} nears the crop edge`);
    }
  }
});

test("buildAvatarSvg is a standalone disc with the spec's own gradient", () => {
  const spec = avatar.avatarSpec("kira");
  const svg = avatar.buildAvatarSvg("kira", 160);
  assert.ok(svg.startsWith("<svg"));
  assert.ok(svg.includes('viewBox="0 0 100 100"'));
  assert.ok(svg.includes('width="160"'));
  assert.ok(svg.includes(`stop-color="#${spec.bg[0]}"`));
  assert.ok(svg.includes(`stop-color="#${spec.bg[1]}"`));
  assert.ok(svg.includes('class="avatar-face"'));
  assert.ok(svg.endsWith("</svg>"));
});

test("initialsFor takes up to two word initials", () => {
  assert.equal(avatar.initialsFor("Kira"), "K");
  assert.equal(avatar.initialsFor("Milo Park"), "MP");
  assert.equal(avatar.initialsFor("  vera  "), "V");
  assert.equal(avatar.initialsFor(""), "");
  assert.equal(avatar.initialsFor(null), "");
  assert.equal(avatar.initialsFor(undefined), "");
});
