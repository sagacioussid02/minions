/**
 * Agent avatars (#347 Phase 3, item 4): one deterministic face per agent,
 * drawn as plain SVG shapes — no generated portrait packs, no network
 * assets. The same seed always yields the same spec, so an agent looks
 * identical on the presence strip, roster cards, the member view, the ask
 * bar and in chat. Mood never changes the face; it only changes how
 * lively the motion is (see components/Avatar.tsx).
 *
 * Composition is designed for the circular crop every surface uses: the
 * face sits in the middle ~55% of the disc and every shape stays inside
 * the safe zone (x 20–80, y 13–80 of the 100×100 viewBox), so nothing
 * touches or crosses the circle's edge at any rendered size — the motif
 * reads as a silhouette at 18px and as a face at 64px.
 */

export type AvatarFaceStyle = "bot" | "round" | "visor";
export type AvatarEyeStyle = "dots" | "happy";
export type AvatarMotif = "antenna" | "ears" | "tuft" | "none";

export type AvatarSpec = {
  /** Background gradient stops, hex without '#'. */
  bg: [string, string];
  /** Face fill. */
  face: string;
  /** Feature ink: eyes, mouth, motif. Always dark — faces are near-white. */
  feature: string;
  faceStyle: AvatarFaceStyle;
  eyeStyle: AvatarEyeStyle;
  motif: AvatarMotif;
  /** Negative animation delay (ms) so the crew doesn't blink in unison. */
  blinkDelayMs: number;
};

const BG_PALETTES: Array<[string, string]> = [
  ["67e8f9", "a78bfa"],
  ["fde68a", "fb7185"],
  ["86efac", "38bdf8"],
  ["f0abfc", "f97316"],
  ["c4b5fd", "2dd4bf"],
  ["fca5a5", "93c5fd"],
  ["a5b4fc", "f0abfc"],
  ["fcd34d", "4ade80"],
];

const FACE_FILLS = ["fff7ed", "ecfdf5", "eff6ff", "fdf4ff", "fefce8", "fff1f2"];
const FEATURE_INKS = ["1e293b", "3730a3", "9a3412", "115e59", "6b21a8", "881337"];
const FACE_STYLES: AvatarFaceStyle[] = ["bot", "round", "visor"];
const EYE_STYLES: AvatarEyeStyle[] = ["dots", "happy"];
const MOTIFS: AvatarMotif[] = ["antenna", "ears", "tuft", "none"];

export function hashSeed(value: string): number {
  let h = 0;
  for (let i = 0; i < value.length; i += 1) {
    h = (h * 31 + value.charCodeAt(i)) >>> 0;
  }
  return h;
}

/**
 * The face for a seed. Each visual dimension hashes the seed with its own
 * suffix, so palette, shape, eyes and motif vary independently — two
 * agents rarely collide on all of them at once.
 */
export function avatarSpec(seed: string): AvatarSpec {
  return {
    bg: BG_PALETTES[hashSeed(seed) % BG_PALETTES.length],
    face: `#${FACE_FILLS[hashSeed(`${seed}:face`) % FACE_FILLS.length]}`,
    feature: `#${FEATURE_INKS[hashSeed(`${seed}:ink`) % FEATURE_INKS.length]}`,
    faceStyle: FACE_STYLES[hashSeed(`${seed}:shape`) % FACE_STYLES.length],
    eyeStyle: EYE_STYLES[hashSeed(`${seed}:eyes`) % EYE_STYLES.length],
    motif: MOTIFS[hashSeed(`${seed}:motif`) % MOTIFS.length],
    blinkDelayMs: -(hashSeed(`${seed}:blink`) % 4600),
  };
}

/**
 * The face shapes as SVG markup (no <svg> wrapper), in a 100×100 viewBox.
 * Eyes carry class "avatar-eye" and the whole head "avatar-face" — the
 * blink/bob keyframes live in globals.css. Shared by the 2D <Avatar>
 * (which injects this into an <svg>) and buildAvatarSvg below.
 */
export function avatarFaceMarkup(spec: AvatarSpec): string {
  const { face, feature } = spec;
  const delay = `style="animation-delay:${spec.blinkDelayMs}ms"`;

  const ears =
    spec.motif === "ears"
      ? `<rect x="20.5" y="46" width="6" height="18" rx="3" fill="${feature}"/>` +
        `<rect x="73.5" y="46" width="6" height="18" rx="3" fill="${feature}"/>`
      : "";
  const antenna =
    spec.motif === "antenna"
      ? `<line x1="50" y1="32" x2="50" y2="21" stroke="${feature}" stroke-width="3.4" stroke-linecap="round"/>` +
        `<circle cx="50" cy="17.5" r="3.8" fill="${feature}"/>`
      : "";
  const tuft =
    spec.motif === "tuft"
      ? `<ellipse cx="42" cy="28" rx="4.2" ry="6.4" fill="${feature}" transform="rotate(-18 42 28)"/>` +
        `<ellipse cx="50" cy="25.5" rx="4.4" ry="7" fill="${feature}"/>` +
        `<ellipse cx="58" cy="28" rx="4.2" ry="6.4" fill="${feature}" transform="rotate(18 58 28)"/>`
      : "";

  const head =
    spec.faceStyle === "bot"
      ? `<rect x="26" y="31" width="48" height="48" rx="15" fill="${face}"/>`
      : `<circle cx="50" cy="55" r="25" fill="${face}"/>`;

  let eyes: string;
  if (spec.faceStyle === "visor") {
    eyes =
      `<rect x="30" y="43" width="40" height="14" rx="7" fill="${feature}"/>` +
      `<ellipse class="avatar-eye" ${delay} cx="42" cy="50" rx="3" ry="3.6" fill="#f8fafc"/>` +
      `<ellipse class="avatar-eye" ${delay} cx="58" cy="50" rx="3" ry="3.6" fill="#f8fafc"/>`;
  } else if (spec.eyeStyle === "happy") {
    eyes =
      `<path class="avatar-eye" ${delay} d="M36.5 53 Q41 46.5 45.5 53" fill="none" stroke="${feature}" stroke-width="3.4" stroke-linecap="round"/>` +
      `<path class="avatar-eye" ${delay} d="M54.5 53 Q59 46.5 63.5 53" fill="none" stroke="${feature}" stroke-width="3.4" stroke-linecap="round"/>`;
  } else {
    eyes =
      `<ellipse class="avatar-eye" ${delay} cx="41" cy="52" rx="3.6" ry="5" fill="${feature}"/>` +
      `<ellipse class="avatar-eye" ${delay} cx="59" cy="52" rx="3.6" ry="5" fill="${feature}"/>`;
  }

  const cheeks =
    `<circle cx="34.5" cy="61.5" r="3.6" fill="#f472b6" opacity="0.45"/>` +
    `<circle cx="65.5" cy="61.5" r="3.6" fill="#f472b6" opacity="0.45"/>`;
  const mouth =
    `<path d="M43 64.5 Q50 70 57 64.5" fill="none" stroke="${feature}" stroke-width="3.2" stroke-linecap="round"/>`;

  return `<g class="avatar-face">${ears}${head}${antenna}${tuft}${cheeks}${eyes}${mouth}</g>`;
}

/**
 * A complete standalone SVG string for a seed — the 3D meeting room
 * paints this onto a texture, so it carries its own background disc and
 * no CSS animation. Same spec, same face as the 2D <Avatar>.
 */
export function buildAvatarSvg(seed: string, size = 96): string {
  const spec = avatarSpec(seed);
  const [from, to] = spec.bg;
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="${size}" height="${size}">` +
    `<defs><linearGradient id="avatar-bg" x1="0" y1="0" x2="1" y2="1">` +
    `<stop offset="0" stop-color="#${from}"/><stop offset="1" stop-color="#${to}"/>` +
    `</linearGradient></defs>` +
    `<circle cx="50" cy="50" r="50" fill="url(#avatar-bg)"/>` +
    avatarFaceMarkup(spec) +
    `</svg>`
  );
}

/** "Kira" → "K", "Milo Park" → "MP", blank/null → "". */
export function initialsFor(name: string | null | undefined): string {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "";
  return words
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("");
}
