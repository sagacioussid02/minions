/**
 * What an engineer seat learns from its reviews (engineer-learning D2, D3).
 *
 * The same rules as `src/minions/learning/reviews.py`: over the seat's last
 * `window` reviewed PRs, a theme raised on `min_prs` or more becomes a line
 * of its prompt. For each line, how many PRs raised the theme before the line
 * first appeared, and how many since. The rules and lines come from
 * `generated/review-themes.json`, so the two sides cannot drift.
 *
 * Pure: no database, no React. Tested by scripts/review-learning-test.cjs.
 */
import rules from "./generated/review-themes.json";

export type ReviewRow = {
  agent_id: string;
  /** "<pr_url>#<role>#<round>" */
  source_id: string;
  themes: string[];
  created_at: string;
};

export type GuidanceLine = { theme: string; line: string; prs: number; window: number };

export type Effect = {
  theme: string;
  line: string;
  before: number;
  beforePrs: number;
  since: number;
  sincePrs: number;
};

export type SeatLearning = {
  seat: string;
  reviewedPrs: number;
  guidance: GuidanceLine[];
  effects: Effect[];
};

const ORDER = rules.themes.map((t) => t.theme);
const LINE = new Map(rules.themes.map((t) => [t.theme, t.line]));

function prOf(row: ReviewRow): string {
  const i = row.source_id.indexOf("#");
  return i < 0 ? row.source_id : row.source_id.slice(0, i);
}

/** The seat's reviews grouped by PR, oldest PR first, each PR's themes as a set. */
export function reviewedPrs(rows: ReviewRow[]): Set<string>[] {
  const byPr = new Map<string, { first: string; themes: Set<string> }>();
  for (const r of rows) {
    const pr = prOf(r);
    const cur = byPr.get(pr) ?? { first: r.created_at, themes: new Set<string>() };
    if (r.created_at < cur.first) cur.first = r.created_at;
    for (const t of r.themes ?? []) cur.themes.add(t);
    byPr.set(pr, cur);
  }
  return [...byPr.values()].sort((a, b) => a.first.localeCompare(b.first)).map((v) => v.themes);
}

function counts(prs: Set<string>[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const themes of prs) for (const t of themes) out.set(t, (out.get(t) ?? 0) + 1);
  return out;
}

export function guidanceFor(rows: ReviewRow[]): GuidanceLine[] {
  const recent = reviewedPrs(rows).slice(-rules.window);
  const lines: GuidanceLine[] = [];
  for (const [theme, n] of counts(recent)) {
    const line = LINE.get(theme);
    if (line && n >= rules.min_prs) lines.push({ theme, line, prs: n, window: recent.length });
  }
  lines.sort((a, b) => b.prs - a.prs || ORDER.indexOf(a.theme) - ORDER.indexOf(b.theme));
  return lines.slice(0, rules.max_lines);
}

export function measured(rows: ReviewRow[]): Effect[] {
  const prs = reviewedPrs(rows);
  const first = new Map<string, number>();
  prs.forEach((_themes, i) => {
    for (const [theme, n] of counts(prs.slice(Math.max(0, i - rules.window + 1), i + 1))) {
      if (n >= rules.min_prs && LINE.has(theme) && !first.has(theme)) first.set(theme, i);
    }
  });
  return [...first.entries()]
    .sort((a, b) => a[1] - b[1] || ORDER.indexOf(a[0]) - ORDER.indexOf(b[0]))
    .map(([theme, i]) => ({
      theme,
      line: LINE.get(theme) ?? theme,
      before: prs.slice(0, i + 1).filter((s) => s.has(theme)).length,
      beforePrs: i + 1,
      since: prs.slice(i + 1).filter((s) => s.has(theme)).length,
      sincePrs: prs.length - i - 1,
    }));
}

/** One entry per seat ("engineer@app", "engineer@app#1"), in seat order. */
export function seatLearning(rows: ReviewRow[]): SeatLearning[] {
  const bySeat = new Map<string, ReviewRow[]>();
  for (const r of rows) bySeat.set(r.agent_id, [...(bySeat.get(r.agent_id) ?? []), r]);
  return [...bySeat.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([seat, seatRows]) => ({
      seat,
      reviewedPrs: reviewedPrs(seatRows).length,
      guidance: guidanceFor(seatRows),
      effects: measured(seatRows),
    }));
}
