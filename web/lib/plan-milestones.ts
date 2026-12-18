// project-direction B5: how a sprint's items trace to the direction.
//
// A plan made against a direction carries `direction_version`; each item
// names a milestone or is off-roadmap. A plan made before any direction
// existed has no version, and "off-roadmap" means nothing for it: the board
// shows neither chips nor a count (no fake state).

type MilestoneItem = { milestone?: string | null };
type MilestonePlan = {
  direction_version?: number | null;
  features?: MilestoneItem[];
  bugs?: MilestoneItem[];
  tech_debt?: MilestoneItem[];
  ops?: MilestoneItem[];
  docs?: MilestoneItem[];
};

const SECTIONS = ["features", "bugs", "tech_debt", "ops", "docs"] as const;

export function hasDirection(plan: MilestonePlan | null | undefined): boolean {
  return plan?.direction_version != null;
}

/** Top-level items with no milestone; null when the plan had no direction. */
export function offRoadmapCount(plan: MilestonePlan | null | undefined): number | null {
  if (!plan || !hasDirection(plan)) return null;
  let n = 0;
  for (const key of SECTIONS) {
    for (const item of plan[key] ?? []) if (!item.milestone) n += 1;
  }
  return n;
}

/** The plan-level line: "Direction v2 · 1 item off-roadmap"; null without one. */
export function roadmapLine(plan: MilestonePlan | null | undefined): string | null {
  const n = offRoadmapCount(plan);
  if (n === null) return null;
  const off = n === 0 ? "every item on the roadmap" : `${n} item${n === 1 ? "" : "s"} off-roadmap`;
  return `Direction v${plan!.direction_version} · ${off}`;
}

/** A per-item chip label, or null when the plan had no direction. */
export function milestoneChip(
  plan: MilestonePlan | null | undefined,
  item: MilestoneItem,
): { label: string; offRoadmap: boolean } | null {
  if (!hasDirection(plan)) return null;
  return item.milestone
    ? { label: item.milestone, offRoadmap: false }
    : { label: "off-roadmap", offRoadmap: true };
}
