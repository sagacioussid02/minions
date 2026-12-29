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

export function unattributedMoney(usd: number): string {
  const r = roundCents(usd);
  const abs = "$" + Math.abs(r).toFixed(2);
  return r < 0 ? "-" + abs : abs;
}

/** The label for the line: corrections when it takes spend away. */
export function unattributedLabel(usd: number, base = "Unattributed"): string {
  return roundCents(usd) < 0 ? base + " corrections" : base;
}
