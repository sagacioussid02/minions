"use client";

import WORDS from "@/lib/generated/project-settings-wording.json";
import type { TeamPreset, TeamSettings } from "@/lib/settings";
import { ENGINEERS, isAdjusted, seatsFor, teamFromPreset } from "@/lib/team";

const W = WORDS.team as Record<string, string>;
const PRESET_ORDER: TeamPreset[] = ["lean", "full"];
const TOGGLES = ["manager", "security", "ui_healthchecker"] as const;

/** The seats a preset gives, in words: "2 Engineers, Principal Engineer, …". */
function seatLine(team: TeamSettings): string {
  const titles = seatsFor(team, "p").map((s) => s.title);
  const engineers = titles.filter((t) => t === "Engineer").length;
  const rest = [...new Set(titles.filter((t) => t !== "Engineer"))];
  return [`${engineers} Engineer${engineers === 1 ? "" : "s"}`, ...rest].join(", ");
}

/**
 * The team choice (team-presets D7): two preset cards, an engineers
 * stepper and the three optional seats. Used by the Team overlay and the
 * onboarding team step. Picking a preset resets every seat to the preset's.
 */
export function TeamChooser({
  value,
  onChange,
  idPrefix,
}: {
  value: TeamSettings;
  onChange: (next: TeamSettings) => void;
  idPrefix: string;
}) {
  return (
    <div className="flex flex-col gap-3">
      <div role="radiogroup" aria-label="Team" className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {PRESET_ORDER.map((preset) => {
          const on = value.preset === preset;
          return (
            <button
              key={preset}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => onChange(teamFromPreset(preset))}
              className={`rounded-lg border p-3 text-left ${
                on ? "border-[var(--accent)] bg-[var(--bg-surface)]" : "border-[var(--line)] hover:border-[var(--text-muted)]"
              }`}
            >
              <span className="block text-sm font-medium text-[var(--text-primary)]">
                {W[preset]}
                {on && isAdjusted(value) ? `, ${W.adjusted}` : ""}
              </span>
              <span className="mt-1 block text-xs text-[var(--text-muted)]">{W[`${preset}_blurb`]}</span>
              <span className="mt-1 block text-[11px] text-[var(--text-muted)]">
                {seatLine(teamFromPreset(preset))}
              </span>
            </button>
          );
        })}
      </div>
      <div className="flex items-center gap-3">
        <label htmlFor={`${idPrefix}-engineers`} className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
          {W.engineers}
        </label>
        <input
          id={`${idPrefix}-engineers`}
          type="number"
          min={ENGINEERS.min}
          max={ENGINEERS.max}
          value={value.engineers}
          onChange={(e) => {
            const n = Math.round(Number(e.target.value));
            if (Number.isFinite(n)) {
              onChange({ ...value, engineers: Math.min(ENGINEERS.max, Math.max(ENGINEERS.min, n)) });
            }
          }}
          className="w-16 rounded-md border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1 text-sm text-[var(--text-primary)]"
        />
      </div>
      <div className="flex flex-wrap gap-4">
        {TOGGLES.map((seat) => (
          <label key={seat} className="flex items-center gap-2 text-sm text-[var(--text-primary)]">
            <input
              type="checkbox"
              checked={value[seat]}
              onChange={(e) => onChange({ ...value, [seat]: e.target.checked })}
            />
            {W[seat]}
          </label>
        ))}
      </div>
      <p className="text-xs text-[var(--text-muted)]">{W.cost}</p>
    </div>
  );
}
