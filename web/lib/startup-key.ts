// beta-startup-lifecycle S-0: the one key for a project generation's startup
// records, `<tenant uuid>:<project uuid>:g<generation>`. It must equal
// Python's `minions.startup.identity.startup_key` for the same inputs; the
// shared fixture tests/fixtures/startup_keys.json is checked by both sides.

const HEX32 = /^[0-9a-f]{32}$/;

/** Canonical uuid text, accepting what Python's uuid.UUID accepts:
 *  any case, with or without hyphens, braces or a `urn:uuid:` prefix. */
export function canonicalUuid(value: string): string {
  let s = String(value).trim().toLowerCase();
  if (s.startsWith("urn:")) s = s.slice(4);
  if (s.startsWith("uuid:")) s = s.slice(5);
  s = s.replace(/^\{/, "").replace(/\}$/, "").replace(/-/g, "");
  if (!HEX32.test(s)) throw new Error(`not a uuid: ${value}`);
  return `${s.slice(0, 8)}-${s.slice(8, 12)}-${s.slice(12, 16)}-${s.slice(16, 20)}-${s.slice(20)}`;
}

export function startupKey(tenantId: string, projectId: string, generation: number): string {
  if (!Number.isInteger(generation) || generation < 1) {
    throw new Error("generation starts at 1");
  }
  return `${canonicalUuid(tenantId)}:${canonicalUuid(projectId)}:g${generation}`;
}
