import WORDS from "@/lib/generated/project-settings-wording.json";
import type { Intent } from "@/lib/settings";
import { IntentOverlay } from "./IntentOverlay";
import type { IntentForm } from "@/lib/intent";

/** The owner's intent on the project page (ten-sprint-plan task 2), with its editor. */
export function IntentPanel({
  project,
  intent,
  version,
  window,
  form,
}: {
  project: string;
  intent: Intent;
  version: number;
  window: number[];
  form: IntentForm;
}) {
  const empty = !intent.vision && intent.targets.length === 0 && intent.sprint_goals.length === 0;
  return (
    <section
      aria-label="Your goals"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <div className="flex items-center justify-between">
        <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Your goals</h2>
        <IntentOverlay project={project} initial={{ project, version, window, form }} trigger={empty ? "Set goals" : "Edit"} />
      </div>
      {empty ? (
        <p className="mt-1 text-sm text-[var(--text-muted)]">{WORDS.intent.empty}</p>
      ) : (
        <div className="mt-2 flex flex-col gap-2 text-sm text-[var(--text-primary)]">
          {intent.vision && <p>{intent.vision}</p>}
          {intent.targets.length > 0 && (
            <ul className="list-disc pl-5">
              {intent.targets.map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          )}
          {intent.sprint_goals.map((g) => (
            <p key={g.sprint}>
              <span className="mr-2 text-xs text-[var(--text-muted)]">Sprint {g.sprint}</span>
              {g.text}
              <span className="ml-2 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                {WORDS.goal_source.owner}
              </span>
            </p>
          ))}
        </div>
      )}
    </section>
  );
}
