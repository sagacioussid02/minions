// Display state for the sidebar spend gauge.
//
// The week window rolls over at Monday 00:00 UTC, so a tenant whose only
// spend happened last week reads week_to_date = 0. That is a *zero week*,
// not missing data — the gauge must not claim "No cost data recorded yet"
// when lifetime spend exists (first-user finding, Dec 6, 2026: Sunday
// evening the gauge flipped to the no-data copy while the same payload
// still showed recorded per-project spend).
//
// #772: a dollar figure is shown only when the ledger recorded rows. A
// zero-dollar row or a net-zero correction is still "recorded" ($0.00
// recorded), which is not the same as no rows: no rows reads as its
// ledger state (no activity / unverified / missing), never $0.00.

import type { LedgerStatus } from "./runs";

export type CostGaugeState =
  | "has_data"
  | "zero_week"
  | "recorded_zero"
  | "no_activity"
  | "unverified"
  | "missing";

export function costGaugeState(summary: {
  today_usd: number;
  week_to_date_usd: number;
  lifetime_usd: number;
  ledger?: { status: Exclude<LedgerStatus, "unreadable"> };
}): CostGaugeState {
  const status = summary.ledger?.status;
  if (status && status !== "recorded") return status;
  if (summary.week_to_date_usd !== 0 || summary.today_usd !== 0) return "has_data";
  if (summary.lifetime_usd !== 0) return "zero_week";
  // Rows recorded and netting to zero; without ledger proof, an older
  // answer with nothing recorded reads as unverified, not $0.00.
  return status === "recorded" ? "recorded_zero" : "unverified";
}
