import { hashSeed, initialsFor, portraitForSeed } from "@/lib/avatar";

/**
 * One agent, one person — everywhere (#347 Phase 3, item 4, revised).
 * The portrait is a locally stored photorealistic headshot chosen by
 * lib/avatar.ts: the same seed shows the same person on the presence
 * strip, roster cards, the member view, the ask bar and in chat. The
 * headshots were composed for this circular crop — face centered with
 * margin on all sides — so the photo reads cleanly from 18px to 64px.
 * The only motion is a near-imperceptible breathing scale on the photo
 * itself (globals.css); the disc, its ring and its shadow stay still,
 * and prefers-reduced-motion turns the motion off. Mood changes the
 * tempo, never the person. An agent with no seed gets a clean initials
 * disc in the same shell — never a broken image.
 */
export function Avatar({
  seed,
  size = 40,
  ring,
  mood = "active",
  className,
  label,
  src,
}: {
  seed: string;
  size?: number;
  ring?: string; // CSS color for a 1.5px halo, e.g. `var(--color-role-engineering)`
  mood?: "active" | "idle" | "leisure";
  className?: string;
  /** Display name for the no-seed fallback's initials. */
  label?: string;
  /**
   * An explicit portrait, overriding the seed's. For surfaces that
   * assign portraits per person rather than per role (the Meet your
   * crew overlay, lib/meet-the-crew.ts) — the seed still drives the
   * motion delay, so the person breathes the same everywhere.
   */
  src?: string | null;
}) {
  const shellStyle = {
    width: size,
    height: size,
    boxShadow: ring
      ? `0 0 0 2px ${ring}, 0 8px 22px color-mix(in srgb, ${ring} 38%, transparent)`
      : "0 8px 18px rgb(15 23 42 / 0.22)",
  } as const;

  const portrait = src !== undefined ? src : portraitForSeed(seed);

  if (!portrait) {
    const initials = initialsFor(label);
    return (
      <span
        className={`avatar-shell relative inline-flex shrink-0 items-center justify-center overflow-hidden rounded-full ${className ?? ""}`}
        style={{
          ...shellStyle,
          background: "linear-gradient(135deg, #e2e8f0, #cbd5e1)",
        }}
        aria-hidden
      >
        {initials ? (
          <span
            className="font-semibold text-slate-600"
            style={{ fontSize: Math.max(9, Math.round(size * 0.38)) }}
          >
            {initials}
          </span>
        ) : (
          <span className="block h-[38%] w-[38%] rounded-full bg-slate-400/50" />
        )}
      </span>
    );
  }

  return (
    <span
      className={`avatar-shell relative inline-flex shrink-0 overflow-hidden rounded-full ${className ?? ""}`}
      style={shellStyle}
      aria-hidden
    >
      {/* Plain <img>, not next/image: the portrait assets are SVG-wrapped
          photos (see lib/avatar.ts), which next/image only serves with
          extra config, and they are already exact-size local files. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={portrait}
        alt=""
        draggable={false}
        className={`avatar-portrait avatar-motion-${mood}`}
        style={{ animationDelay: `${-(hashSeed(seed) % 5200)}ms` }}
      />
    </span>
  );
}
