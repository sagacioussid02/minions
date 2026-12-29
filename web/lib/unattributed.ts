/**
 * How an Unattributed remainder reads (#772 follow-up). The remainder is
 * signed: spend logged with no project or run is positive, and a
 * correction logged that way is negative. Both are shown, so the lines
 * on the page always add up to the total above them; a negative one is
 * named as corrections, never hidden or shown as $0.00.
 */
export function hasUnattributed(usd: number): boolean {
  return Math.abs(usd) >= 0.005;
}

export function unattributedMoney(usd: number): string {
  const abs = "$" + Math.abs(usd).toFixed(2);
  return usd < 0 ? "-" + abs : abs;
}

/** The label for the line: corrections when it takes spend away. */
export function unattributedLabel(usd: number, base = "Unattributed"): string {
  return usd < 0 ? base + " corrections" : base;
}
