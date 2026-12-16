/**
 * Agent avatars (#347 Phase 3, item 4, revised per owner feedback):
 * photorealistic portraits, not drawn faces. Every agent is a fictional
 * company person — a generated corporate headshot stored locally under
 * public/avatars/ — and the same agent shows the same portrait on the
 * presence strip, roster cards, the member view, the ask bar and in
 * chat. The portraits were composed for the circular crop every surface
 * uses: face centered with margin on all sides, so nothing clips at
 * 18px or at 64px. Each asset is a JPEG photo carried in a thin SVG
 * wrapper (an <image> with a data URI): the agent tooling that pushes
 * to this repo accepts text files only, and browsers render the wrapper
 * identically to the bare photo. Swapping in raw .jpg files later is a
 * rename plus a path change here.
 *
 * The mapping is a pure function of the seed (an agent id like
 * "principal_engineer@hello-minions", a bare role like "devops", or a
 * display name like "Kira"):
 *  - named regulars resolve through AVATAR_CAST, keyed by role, so Kira
 *    is Kira on every project and every surface;
 *  - any other seed hashes deterministically into AVATAR_POOL, a set of
 *    additional distinct portraits, so dormant seats still look like
 *    people — never a bot face, never a broken image;
 *  - an empty seed returns null and the caller renders the initials
 *    disc fallback instead.
 *
 * Mood never changes the portrait; it only changes the motion's tempo
 * (see components/Avatar.tsx).
 */

const CAST: Record<string, string> = {
  product_owner: "/avatars/cast-product-owner.svg",
  vera: "/avatars/cast-product-owner.svg",
  principal_engineer: "/avatars/cast-principal-engineer.svg",
  kira: "/avatars/cast-principal-engineer.svg",
  devops: "/avatars/cast-devops.svg",
  cloud_devops: "/avatars/cast-devops.svg",
  milo: "/avatars/cast-devops.svg",
  manager: "/avatars/cast-manager.svg",
  engineer: "/avatars/cast-engineer.svg",
  tech_team_lead: "/avatars/cast-tech-lead.svg",
  tech_lead: "/avatars/cast-tech-lead.svg",
  planning: "/avatars/cast-planning.svg",
  ceo: "/avatars/cast-ceo.svg",
};

export const AVATAR_CAST: Readonly<Record<string, string>> = CAST;

export const AVATAR_POOL: readonly string[] = [
  "/avatars/pool-1.svg",
  "/avatars/pool-2.svg",
  "/avatars/pool-3.svg",
  "/avatars/pool-4.svg",
  "/avatars/pool-5.svg",
  "/avatars/pool-6.svg",
  "/avatars/pool-7.svg",
  "/avatars/pool-8.svg",
];

export function hashSeed(value: string): number {
  let h = 0;
  for (let i = 0; i < value.length; i += 1) {
    h = (h * 31 + value.charCodeAt(i)) >>> 0;
  }
  return h;
}

/**
 * The identity key of a seed: the role part of "role@project", lowercased
 * with whitespace folded to underscores. Bare roles and display names
 * pass through the same normalisation, so "Kira", "kira" and
 * "principal_engineer@hello-minions" key consistently.
 */
export function seedKey(seed: string): string {
  return seed.split("@")[0].trim().toLowerCase().replace(/\s+/g, "_");
}

/**
 * The portrait for a seed, or null when there is no seed at all (the
 * caller then renders the initials-disc fallback). Cast members always
 * get their own portrait; everyone else gets a stable pool portrait.
 */
export function portraitForSeed(seed: string | null | undefined): string | null {
  if (!seed || !seed.trim()) return null;
  const key = seedKey(seed);
  const cast = CAST[key];
  if (cast) return cast;
  return AVATAR_POOL[hashSeed(key) % AVATAR_POOL.length];
}

/**
 * A neutral, face-free disc as an SVG string — the 3D meeting room
 * paints this as the texture fallback for a seat with no portrait
 * (in practice only a missing seed; every real seed maps to a
 * portrait). Soft gradient + the seat's initials, nothing drawn that
 * pretends to be a face.
 */
export function neutralAvatarSvg(seed: string, size = 96): string {
  const key = seedKey(seed || "");
  const initials = initialsFor(key.replace(/_/g, " "));
  const hue = hashSeed(key || "minions") % 360;
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="${size}" height="${size}">` +
    `<defs><linearGradient id="avatar-bg" x1="0" y1="0" x2="1" y2="1">` +
    `<stop offset="0" stop-color="hsl(${hue} 32% 78%)"/><stop offset="1" stop-color="hsl(${(hue + 40) % 360} 30% 62%)"/>` +
    `</linearGradient></defs>` +
    `<circle cx="50" cy="50" r="50" fill="url(#avatar-bg)"/>` +
    (initials
      ? `<text x="50" y="60" font-family="system-ui, sans-serif" font-size="30" font-weight="600" fill="#334155" text-anchor="middle">${initials}</text>`
      : "") +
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
