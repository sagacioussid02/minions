/**
 * Preview/full-text split for expandable inline text (#246).
 *
 * Long story summaries and goals used to be hard-truncated on sprint cards
 * with only a hover title as the "expansion" — unusable on touch and easy
 * to miss. `previewText` decides the split; `ExpandableText` renders the
 * preview as a <details> summary so the full text is one click/tap away.
 */
export function previewText(
  text: string,
  max: number,
): { truncated: boolean; preview: string } {
  if (text.length <= max) return { truncated: false, preview: text };
  return { truncated: true, preview: `${text.slice(0, max - 1)}…` };
}
