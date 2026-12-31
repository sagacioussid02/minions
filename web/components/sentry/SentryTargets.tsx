import { monitoredUrl, setupHint, type SentryTarget } from "@/lib/sentry";

function ago(at: string | null, now: Date): string | null {
  if (!at) return null;
  const mins = Math.round((now.getTime() - new Date(at).getTime()) / 60000);
  if (mins < 60) return `${Math.max(mins, 1)} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

function sourceLabel(url: string): string {
  return new URL(url).hostname.endsWith(".github.io") ? "GitHub Pages deployment" : "deployment";
}

/**
 * What each project is watching, and where the URL came from (#262, D6). A
 * project without one says what's missing: the App permission, or a deploy.
 */
export function SentryTargets({ targets, now = new Date() }: { targets: SentryTarget[]; now?: Date }) {
  if (targets.length === 0) return null;
  return (
    <section aria-label="Project monitoring setup" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]">
      <ul className="divide-y divide-[var(--line)]">
        {targets.map((t) => {
          const url = monitoredUrl(t);
          const hint = url ? null : setupHint(t);
          return (
            <li key={t.project} data-sentry-target={t.project} className="flex flex-col gap-0.5 px-4 py-3 text-sm">
              <span className="font-medium text-[var(--text-primary)]">{t.project}</span>
              {url ? (
                <span className="text-xs text-[var(--text-muted)]">
                  <a href={url} target="_blank" rel="noreferrer" className="text-[var(--accent)] hover:underline">
                    {url}
                  </a>
                  {` · from ${sourceLabel(url)}`}
                  {t.seenAt ? `, ${ago(t.seenAt, now)}` : ""}
                </span>
              ) : (
                <span
                  className={`text-xs ${hint?.tone === "attention" ? "text-[var(--accent)]" : "text-[var(--text-muted)]"}`}
                >
                  {hint?.text}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
