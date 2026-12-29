/**
 * The one client read of /api/cost (#772), shared by every poller of the
 * ["cost", scope] query so they agree. The cache is keyed by the scope
 * fingerprint the server render carried, so switching tenant or preview
 * starts a new entry; a response for another scope is discarded, and a
 * failed read keeps the last answer and marks it stale (the query's error
 * state), never zero.
 */
import { CostSummarySchema, type CostSummary } from "./schemas";

export function costScope(summary: Pick<CostSummary, "provenance">): string {
  return summary.provenance?.tenant_fp ?? "unscoped";
}

export function costQueryKey(scope: string): readonly ["cost", string] {
  return ["cost", scope] as const;
}

export async function fetchCostFor(scope: string): Promise<CostSummary> {
  const r = await fetch("/api/cost", { cache: "no-store" });
  if (!r.ok) throw new Error("spend unreadable");
  const parsed = CostSummarySchema.safeParse(await r.json());
  if (!parsed.success) throw new Error("spend unreadable");
  if (costScope(parsed.data) !== scope) throw new Error("spend answer was for another scope");
  return parsed.data;
}
