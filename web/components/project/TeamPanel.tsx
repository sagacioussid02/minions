import WORDS from "@/lib/generated/project-settings-wording.json";
import type { TeamSettings } from "@/lib/settings";
import type { TeamPanelData } from "@/lib/team-panel";
import { TeamOverlay } from "./TeamOverlay";

const W = WORDS.team as Record<string, string>;

/** Who works on the project (team-presets D7), with the Team overlay. */
export function TeamPanel({
  project,
  version,
  team,
  data,
}: {
  project: string;
  version: number;
  team: TeamSettings | null;
  data: TeamPanelData;
}) {
  return (
    <section aria-label="Team" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4">
      <div className="flex items-center justify-between">
        <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
          Team{data.chosen ? ` · ${data.label}` : ""}
        </h2>
        <TeamOverlay project={project} version={version} team={team} trigger={data.chosen ? "Change team" : "Choose a team"} />
      </div>
      {!data.chosen ? (
        <p className="mt-1 text-sm text-[var(--text-muted)]">{data.notice}</p>
      ) : (
        <>
          <ul className="mt-2 grid grid-cols-1 gap-1 text-sm sm:grid-cols-2">
            {data.members.map((m) => (
              <li key={m.id} className="text-[var(--text-primary)]">
                {m.name ? `${m.name} · ` : ""}
                {m.title}
                {m.shared && <span className="ml-2 text-[10px] text-[var(--text-muted)]">{W.shared}</span>}
              </li>
            ))}
          </ul>
          {data.former.length > 0 && (
            <div className="mt-3">
              <h3 className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">{W.former}</h3>
              <ul className="mt-1 text-sm text-[var(--text-muted)]">
                {data.former.map((m) => (
                  <li key={m.id}>
                    {m.name ? `${m.name} · ` : ""}
                    {m.title}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
