import { healthCheckEvidence } from "@/lib/evidence";
import type { SiteHealth } from "@/lib/schemas";

const STATE_WORD = {
  verified: "Verified",
  failing: "Failing",
  unverified: "Unverified",
  stale: "Stale",
} as const;

const PILL_CLASS = {
  verified: "bg-[var(--green-bg)] text-[var(--green)]",
  failing: "bg-[var(--red-bg)] text-[var(--red)]",
  unverified: "bg-[var(--amber-bg)] text-[var(--gold)]",
  stale: "bg-[var(--amber-bg)] text-[var(--gold)]",
} as const;

/**
 * Site health, as a card in its own right (#347 Phase 4, from the Lively
 * Home mock): the headline is a count of checks — "N of M checks verified"
 * — and every declared check carries a pill with the probe result behind
 * its state (the HTTP status a verified or failing check recorded; an
 * unverified check is gold, never green). The site is not called healthy
 * until every check is verified, and the card says so. Same
 * healthCheckEvidence rows the evidence drawer showed in Phase 2 — the
 * drawer is gone, the evidence is now the card. Same listSiteHealth
 * samples the Sentry page renders; nothing here is computed twice.
 */
export function HealthEvidence({ siteHealth }: { siteHealth: SiteHealth }) {
  // One as-of for the whole card (#794 re-review): cached payloads are
  // reclassified against this instant, so an old "verified" ages here
  // instead of rendering green indefinitely.
  const checks = healthCheckEvidence(siteHealth, new Date());
  if (checks.length === 0) return null;
  const verified = checks.filter((c) => c.state === "verified").length;
  const allVerified = verified === checks.length;
  return (
    <section
      aria-label="Site health"
      className="rounded-2xl border border-[var(--line)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow)]"
    >
      <p className="eyebrow">Site health</p>
      <h2 className="mt-1 text-xl font-semibold tracking-tight text-[var(--text-primary)]">
        {verified} of {checks.length} checks verified
      </h2>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        {allVerified
          ? "Every declared check has a passing probe behind it."
          : "Not called healthy until every check is verified — the probe result behind each one is below."}
      </p>
      <ul className="mt-3 flex flex-col gap-2">
        {checks.map((c, i) => (
          <li
            key={`${c.project}-${c.label}-${i}`}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm"
          >
            <span
              className={`chrome-sans shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${PILL_CLASS[c.state]}`}
            >
              {STATE_WORD[c.state]}
              {c.status_code !== null && ` · ${c.status_code}`}
            </span>
            <span className="text-[var(--text-primary)]">
              {c.label}
              <span className="text-[var(--text-muted)]"> · {c.project}</span>
            </span>
            <span className="text-xs text-[var(--text-muted)]">{c.detail}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
