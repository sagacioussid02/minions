import type { Section } from "@/lib/crew-context";

/**
 * What the crew knows (crew-context D5): the context every agent on this
 * project reads before it acts, section by section, with the record each
 * came from. Collapsed by default.
 */
export function CrewContextPanel({ sections }: { sections: Section[] }) {
  return (
    <details
      aria-label="What the crew knows"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <summary className="cursor-pointer text-xs uppercase tracking-wider text-[var(--text-muted)]">
        What the crew knows
      </summary>
      <p className="mt-2 text-xs text-[var(--text-muted)]">
        Every agent on this project reads this before it acts. It is built from the records on this page.
      </p>
      <div className="mt-3 flex flex-col gap-3">
        {sections.map((s) => (
          <div key={s.key}>
            <h3 className="text-sm font-medium text-[var(--text-primary)]">
              {s.title}
              {s.source && <span className="ml-2 text-xs font-normal text-[var(--text-muted)]">from {s.source}</span>}
            </h3>
            {s.missing ? (
              <p className="mt-1 text-xs italic text-[var(--text-muted)]">{s.missing}</p>
            ) : s.lines.length === 0 ? (
              <p className="mt-1 text-xs italic text-[var(--text-muted)]">Nothing recorded yet.</p>
            ) : (
              <ul className="mt-1 list-disc pl-5 text-sm text-[var(--text-primary)]">
                {s.lines.map((l, i) => (
                  <li key={i}>{l}</li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>
    </details>
  );
}
