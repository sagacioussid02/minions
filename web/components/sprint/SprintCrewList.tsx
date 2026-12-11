"use client";

import { Avatar } from "@/components/Avatar";
import { prettyRole } from "@/lib/roles";
import type { SprintCrew, SprintCrewMember } from "@/lib/sprint-crew";

/**
 * The crew working one project's sprint (#294): who, their load in points,
 * and whether the planner's WIP cap leaves them room — with a Talk button
 * that opens the existing per-agent chat holding this sprint's context.
 */
export function SprintCrewList({
  crew,
  onTalk,
}: {
  crew: SprintCrew;
  onTalk: (member: SprintCrewMember) => void;
}) {
  if (crew.members.length === 0 && crew.unassigned_count === 0) return null;
  return (
    <div className="mt-2 border-t border-[var(--line)] pt-2">
      <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
        Crew on this sprint
      </div>
      <ul className="mt-1.5 flex flex-col gap-1.5">
        {crew.members.map((m) => (
          <li key={m.agent_id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px]">
            <Avatar seed={m.agent_id} size={20} />
            <span className="font-medium text-[var(--text-primary)]">{m.display_name}</span>
            <span className="text-[var(--text-muted)]">
              {prettyRole(m.role)}
              {m.model_tier ? ` · ${m.model_tier}` : ""}
            </span>
            <span className="text-[var(--text-muted)]">
              {m.points_taken} pts · {m.points_done} done
              {m.in_review > 0 ? ` · ${m.in_review} in review` : ""}
              {m.blocked > 0 ? ` · ${m.blocked} blocked` : ""}
            </span>
            <span className={m.at_capacity ? "font-medium text-[var(--state-warn)]" : "text-[var(--text-muted)]"}>
              {m.at_capacity
                ? "at capacity"
                : `${m.slots_left} slot${m.slots_left === 1 ? "" : "s"} left`}
            </span>
            <button
              type="button"
              onClick={() => onTalk(m)}
              className="ml-auto rounded-md bg-[var(--accent)]/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--accent)] hover:bg-[var(--accent)]/25"
            >
              Talk
            </button>
          </li>
        ))}
      </ul>
      {crew.unassigned_count > 0 && (
        <p className="mt-1.5 text-[10px] text-[var(--text-muted)]">
          {crew.unassigned_count} unassigned ({crew.unassigned_points} pts) — every eligible
          agent is at the WIP cap; the backlog sweep assigns them as slots free up.
        </p>
      )}
    </div>
  );
}
