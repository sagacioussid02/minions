import Link from "next/link";
import { GuidancePanel } from "@/components/crew/GuidancePanel";

/**
 * "Your instructions": where the owner reads and edits standing guidance.
 * The plan awaiting approval is pinned at the top of Home with its origin
 * tags, so this card links to it instead of listing it again.
 */
export function InstructionsCard({ pendingCount }: { pendingCount: number }) {
  return (
    <section
      aria-label="Your instructions"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4"
    >
      <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
        Your instructions
      </h2>
      {pendingCount > 0 && (
        <p className="mt-1 text-xs">
          <Link href="#pending-decision" className="text-[var(--accent)] hover:underline">
            See what the crew is asking to do now ↑
          </Link>
        </p>
      )}
      <GuidancePanel />
    </section>
  );
}
