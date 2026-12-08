// Issue #223 regression check: the sprint board Reject flow must not depend
// on the native prompt() dialog (suppressed in embedded webviews and some
// privacy configs, which made Reject a silent no-op). Reject must use the
// inline reason input + Confirm reject control, and mutation errors must
// stay rendered on the card (errMsg).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, "..", "components", "sprint", "SprintBoard.tsx"), "utf8");

const failures = [];
if (src.includes("prompt(")) failures.push("SprintBoard.tsx still calls the native prompt() dialog");
if (!src.includes("Confirm reject")) failures.push("inline 'Confirm reject' control is missing");
if (!src.includes("setShowReject")) failures.push("inline reject confirmation state is missing");
if (!src.includes("reject.mutate(rejectReason")) failures.push("confirm does not call the reject mutation with the inline reason");
if (!src.includes("errMsg")) failures.push("mutation error rendering (errMsg) is missing");

if (failures.length > 0) {
  console.error("check-reject-flow FAILED:");
  for (const f of failures) console.error(` - ${f}`);
  process.exit(1);
}
console.log("check-reject-flow: OK — Reject is inline, no native dialog calls");
