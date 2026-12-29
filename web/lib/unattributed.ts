/**
 * How an Unattributed remainder reads (#772 follow-up). The remainder is
 * signed: spend logged with no project or run is positive, and a
 * correction logged that way is negative. Reads keep the raw signed
 * value; this module is the ONE display policy that turns it into cents,
 * so the sidebar, the spend page and the project line all agree (Dot
 * #784 r1). Half a cent rounds away from zero, both signs, and a value
 * that rounds to zero is 0, never -0.
 */
export function roundCents(usd: number): number {
  if (!Number.isFinite(usd)) return 0;
  // The 1e-9 nudge keeps binary halves (0.015 is 0.01499999...) at half.
  const r = (Math.sign(usd) * Math.round(Math.abs(usd) * 100 + 1e-9)) / 100;
  return r === 0 ? 0 : r;
}

export function hasUnattributed(usd: number): boolean {
  return roundCents(usd) !== 0;
}

/** Every compared dollar amount on spend surfaces (headline, lifetime,
 * group, project and Unattributed lines) goes through this, so one raw
 * value always reads the same (Dot #784 r2). */
export function usd(value: number): string {
  const r = roundCents(value);
  const abs = "$" + Math.abs(r).toFixed(2);
  return r < 0 ? "-" + abs : abs;
}

export function unattributedMoney(value: number): string {
  return usd(value);
}

/** The line for spend recorded under a display name that more than one
 * project row resolves to. It states the aggregate and never compares it
 * with one project's limit; limits still apply to each project. A count
 * that was not supplied is "more than one", never a guessed number. */
export function sharedNameNote(shared: number | undefined): string {
  const who = shared !== undefined && shared > 1 ? `${shared} projects` : "more than one project";
  return `shared by ${who}, so this aggregate can't be compared with any one project's limit; each project's own limit still applies`;
}

/** The label for the line: corrections when it takes spend away. */
export function unattributedLabel(usd: number, base = "Unattributed"): string {
  return roundCents(usd) < 0 ? base + " corrections" : base;
}
