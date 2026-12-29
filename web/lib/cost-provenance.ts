/**
 * Provenance attached to every spend answer (#772): which deployment and
 * which database served it, for which scope, when, and how many ledger
 * rows it rests on. Home polls /api/cost through a shared query cache, so
 * the static footer stamp cannot attribute a poll; this travels with the
 * response itself.
 *
 * Server only. The tenant appears only as an opaque fingerprint, never
 * its id, and the database only as host and name, never the URL.
 */
import { createHash, randomUUID } from "node:crypto";
import { buildInfo, dbEndpointLabel } from "./build-info";
import { readerConnectionString } from "./db";

export type CostProvenance = {
  deployment_id: string;
  env: string;
  commit: string;
  /**
   * Host and database name of the endpoint the reader's client is
   * configured for. A configured endpoint, not proof of which branch or
   * data actually answered.
   */
  db_label: string;
  /** Opaque, stable per tenant scope; tells two scopes apart, reveals no id. */
  tenant_fp: string;
  request_id: string;
  /** The database's clock at the read, ISO. */
  source_at: string;
  ledger_rows: number;
};

export function tenantFingerprint(tenantId: string): string {
  return createHash("sha256")
    .update(`minions-cost-scope:v1:${tenantId.trim().toLowerCase()}`)
    .digest("hex")
    .slice(0, 12);
}

/** A request id that is safe to show: the platform's when it is one. */
export function safeRequestId(header: string | null | undefined): string {
  const v = (header ?? "").trim();
  return /^[A-Za-z0-9:._-]{1,128}$/.test(v) ? v : randomUUID();
}

/** A spend answer with who served it attached. */
export function withProvenance<T extends { ledger: { source_at: string; effective_rows: number } }>(
  summary: T,
  tenantId: string,
  requestId?: string | null,
): T & { provenance: CostProvenance } {
  return {
    ...summary,
    provenance: costProvenance({
      tenantId,
      requestId,
      sourceAt: summary.ledger.source_at,
      ledgerRows: summary.ledger.effective_rows,
    }),
  };
}

export function costProvenance(input: {
  tenantId: string;
  requestId?: string | null;
  sourceAt: string;
  ledgerRows: number;
}): CostProvenance {
  const info = buildInfo();
  return {
    deployment_id: info.deploymentId,
    env: info.env,
    commit: info.commit,
    db_label: dbEndpointLabel(readerConnectionString()),
    tenant_fp: tenantFingerprint(input.tenantId),
    request_id: safeRequestId(input.requestId),
    source_at: input.sourceAt,
    ledger_rows: input.ledgerRows,
  };
}
