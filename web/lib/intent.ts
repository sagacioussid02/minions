/**
 * The owner's intent on the web (ten-sprint-plan task 2): the overlay's form,
 * and the one save path the overlay route and onboarding share. Goals are by
 * sprint number, for the next 4 sprints only; no field holds a date.
 */
import type { sql as SqlFn } from "./db";
import {
  currentSprint,
  goalsWindow,
  loadSettings,
  saveSettings,
  StaleSettingsError,
  type Intent,
} from "./settings";
import { applyChange, goalsOutsideWindow, IntentChange } from "./settings-input";

type Sql = ReturnType<typeof SqlFn>;

/** What the form holds: targets one per line, a goal per window slot. */
export type IntentForm = { vision: string; targets: string; goals: string[] };

export function formFromIntent(intent: Intent, window: number[]): IntentForm {
  return {
    vision: intent.vision,
    targets: intent.targets.join("\n"),
    goals: window.map((n) => intent.sprint_goals.find((g) => g.sprint === n)?.text ?? ""),
  };
}

/** The form as an `intent` change; goals[i] is for window[i]; blanks are dropped. */
export function changeFromForm(form: IntentForm, window: number[]): IntentChange {
  return {
    kind: "intent",
    vision: form.vision.trim(),
    targets: form.targets
      .split("\n")
      .map((t) => t.trim())
      .filter(Boolean),
    sprint_goals: window
      .map((sprint, i) => ({ sprint, text: (form.goals[i] ?? "").trim() }))
      .filter((g) => g.text !== ""),
  };
}

export function formIsEmpty(form: Partial<IntentForm>): boolean {
  return !(form.vision ?? "").trim() && !(form.targets ?? "").trim() && !(form.goals ?? []).some((g) => g.trim());
}

/** The first problem with a change, in the owner's words, or null. */
export function intentProblem(change: unknown): string | null {
  const r = IntentChange.safeParse(change);
  if (r.success) return null;
  const issue = r.error.issues[0];
  if (!issue) return "Check the goals and try again.";
  if (issue.message === "Name sprints, not dates." || issue.message === "One goal per sprint.") return issue.message;
  const where = issue.path[0];
  if (where === "vision") return "The vision is at most 600 characters.";
  if (where === "targets") return "Up to 5 targets, each at most 200 characters.";
  return "Each sprint goal is at most 200 characters.";
}

export type IntentSaveResult =
  | { ok: true; version: number }
  | { ok: false; status: 400 | 409; message: string };

/**
 * Save the project's intent from a form: window from the project's sprints,
 * validated, compare-and-set on `expectedVersion` (null: whatever is stored
 * now, as onboarding has no page version to compare).
 */
export async function saveIntent(
  db: Sql,
  tenantId: string,
  name: string,
  form: IntentForm,
  opts: { by: string; founder?: boolean; expectedVersion: number | null },
): Promise<IntentSaveResult> {
  const window = goalsWindow(await currentSprint(db, tenantId, name));
  const change = changeFromForm(form, window);
  const problem = intentProblem(change);
  if (problem) return { ok: false, status: 400, message: problem };
  const outside = goalsOutsideWindow(change as IntentChange, window);
  if (outside.length > 0) {
    return { ok: false, status: 400, message: `Goals can be set for sprints ${window[0]} to ${window.at(-1)}.` };
  }
  const loaded = await loadSettings(db, tenantId, name, { founder: opts.founder });
  if (opts.expectedVersion !== null && loaded.version !== opts.expectedVersion) {
    return { ok: false, status: 409, message: `The goals for ${name} were changed by someone else. Reload and try again.` };
  }
  try {
    const next = applyChange(loaded.settings, change as IntentChange, Date.now());
    const version = await saveSettings(db, tenantId, name, next, loaded.version, loaded.settings, opts.by);
    return { ok: true, version };
  } catch (err) {
    if (err instanceof StaleSettingsError) return { ok: false, status: 409, message: err.message };
    throw err;
  }
}
