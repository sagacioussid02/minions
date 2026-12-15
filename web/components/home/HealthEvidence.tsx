import { healthCheckEvidence } from "@/lib/evidence";
import type { SiteHealth } from "@/lib/schemas";

const STATE_WORD = {
  verified: "Verified",
  failing: "Failing",
  unverified: "Unverified",
} as const;

const STATE_CLASS = {
  verified: "text-[var(--state-success)]",
  failing: "text-[var(--state-danger)]",
  unverified: "text-[var(--text-muted)]",
} as const;

/**
 * The evidence drawer for the sidebar's site-health count (#347 Phase 2):
 * every declared check with the probe result behind its state — the HTTP
 * status and latency a verified check actually recorded, the error a
 * failing one recorded, and for an unverified check the honest absence
 * (declared, never probed). Same listSiteHealth samples the Sentry page
 * renders; nothing here is computed twice.
 */
export function HealthEvidence({ siteHealth }: { siteHealth: SiteHealth }) {
  const checks = healthCheckEvidence(siteHealth);
  if (checks.length === 0) return null;
  return (
    <details className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] px-4 py-3">
      <summary className="cursor-pointer text-sm font-medium text-[var(--text-primary)]">
        Site health — show me why
        <span className="ml-2 text-xs font-normal text-[var(--text-muted)]">
          the probe result behind every check in the Site health count
        </span>
      </summary>
      <ul className="mt-3 flex flex-col gap-2">
        {checks.map((c, i) => (
          <li key={`${c.project}-${c.label}-${i}`} className="flex flex-wrap items-baseline gap-x-3 text-sm">
            <span className={`text-xs font-semibold uppercase tracking-wider ${STATE_CLASS[c.state]}`}>
              {STATE_WORD[c.state]}
            </span>
            <span className="text-[var(--text-primary)]">
              {c.label}
              <span className="text-[var(--text-muted)]"> · {c.project}</span>
            </span>
            <span className="text-xs text-[var(--text-muted)]">{c.detail}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
