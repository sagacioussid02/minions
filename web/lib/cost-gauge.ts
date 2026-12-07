// Display state for the sidebar spend gauge.
//
// The week window rolls over at Monday 00:00 UTC, so a tenant whose only
// spend happened last week reads week_to_date = 0. That is a *zero week*,
// not missing data — the gauge must not claim "No cost data recorded yet"
// when lifetime spend exists (first-user finding, Dec 6, 2026: Sunday
// evening the gauge flipped to the no-data copy while the same payload
// still showed recorded per-project spend).

export type CostGaugeState = "has_data" | "zero_week" | "no_data";

export function costGaugeState(summary: {
  today_usd: number;
  week_to_date_usd: number;
  lifetime_usd: number;
}): CostGaugeState {
  if (summary.week_to_date_usd > 0 || summary.today_usd > 0) return "has_data";
  if (summary.lifetime_usd > 0) return "zero_week";
  return "no_data";
}
