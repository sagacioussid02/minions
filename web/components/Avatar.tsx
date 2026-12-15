import { avatarFaceMarkup, avatarSpec, initialsFor } from "@/lib/avatar";

export { buildAvatarSvg } from "@/lib/avatar";

/**
 * One agent, one face — everywhere (#347 Phase 3, item 4). The face is a
 * deterministic SVG from lib/avatar.ts: the same seed renders the same
 * character on the presence strip, roster cards, the member view, the
 * ask bar and in chat, at any size. The motif is composed inside the
 * circular crop with padding on every side, and the animation lives in
 * the face itself (blinking eyes, a gentle bob — globals.css) instead of
 * rocking the whole disc. Mood only changes the motion's tempo, never
 * the identity. An agent with no seed gets a clean initials disc in the
 * same style — never a broken image.
 */
export function Avatar({
  seed,
  size = 40,
  ring,
  mood = "active",
  className,
  label,
}: {
  seed: string;
  size?: number;
  ring?: string; // CSS color for a 1.5px halo, e.g. `var(--color-role-engineering)`
  mood?: "active" | "idle" | "leisure";
  className?: string;
  /** Display name for the no-seed fallback's initials. */
  label?: string;
}) {
  const shellStyle = {
    width: size,
    height: size,
    boxShadow: ring
      ? `0 0 0 2px ${ring}, 0 8px 22px color-mix(in srgb, ${ring} 38%, transparent)`
      : "0 8px 18px rgb(15 23 42 / 0.22)",
  } as const;

  if (!seed) {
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

  const spec = avatarSpec(seed);
  return (
    <span
      className={`avatar-shell relative inline-flex shrink-0 ${className ?? ""}`}
      style={{ width: size, height: size }}
      aria-hidden
    >
      <span
        className="absolute inset-0 overflow-hidden rounded-full"
        style={{
          ...shellStyle,
          background: `linear-gradient(135deg, #${spec.bg[0]}, #${spec.bg[1]})`,
        }}
      >
        <svg
          viewBox="0 0 100 100"
          className={`avatar-motion-${mood}`}
          dangerouslySetInnerHTML={{ __html: avatarFaceMarkup(spec) }}
        />
      </span>
    </span>
  );
}
