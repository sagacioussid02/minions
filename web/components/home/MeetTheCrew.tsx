"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Avatar } from "@/components/Avatar";
import {
  meetCrewSeenKey,
  shouldAutoOpenCrewIntro,
  type CrewIntro,
} from "@/lib/meet-the-crew";
import { prettyRole } from "@/lib/roles";

/**
 * "Meet your crew" (owner direction, Dec 16, 2026): one overlay that
 * introduces the org's crew — every member as a row in a single list,
 * each with a hello composed from their stored role and specialties
 * (lib/meet-the-crew). The crew is org-level: the same people work
 * across all of the tenant's projects, and the header says so.
 *
 * It opens by itself exactly once per tenant per browser (a
 * localStorage seen-flag), and a "Meet the crew" pill beside the
 * presence strip reopens it any time. An empty roster renders nothing:
 * no auto-open, no pill.
 */
export function MeetTheCrew({
  members,
  tenantId,
}: {
  members: CrewIntro[];
  tenantId: string | null;
}) {
  const [open, setOpen] = useState(false);
  const seenKey = meetCrewSeenKey(tenantId);

  const markSeen = () => {
    try {
      window.localStorage.setItem(seenKey, new Date().toISOString());
    } catch {
      // Private browsing / storage off: the overlay just behaves like a
      // manual one — it may auto-open again next visit, never an error.
    }
  };

  // Auto-open once per tenant on the first Home load that has a crew.
  useEffect(() => {
    let seen = false;
    try {
      seen = window.localStorage.getItem(seenKey) !== null;
    } catch {
      seen = false;
    }
    if (shouldAutoOpenCrewIntro(seen, members.length)) {
      setOpen(true);
      markSeen();
    }
    // First mount only: the seen decision belongs to the load that
    // arrived with this member list, not to later polls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open ]);

  if (members.length === 0) return null;

  const openOverlay = () => {
    setOpen(true);
    markSeen();
  };

  return (
    <>
      <div>
        <button
          type="button"
          onClick={openOverlay}
          className="rounded-full border border-dashed border-[var(--line)] px-3 py-1.5 text-xs text-[var(--text-muted)] transition-colors hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)]"
        >
          Meet the crew
        </button>
      </div>
      {open && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/25 p-4 backdrop-blur-sm"
          onClick={() => setOpen(false)}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Meet your crew"
            className="flex max-h-[85vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-4 border-b border-[var(--line)] px-5 py-4">
              <div>
                <h2 className="text-base font-semibold text-[var(--text-primary)]">
                  Meet your crew
                </h2>
                <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                  One crew works across all your projects. Here&apos;s
                  everyone on it — say hello.
                </p>
              </div>
              <button
                type="button"
                autoFocus
                onClick={() => setOpen(false)}
                aria-label="Close"
                className="rounded-full border border-[var(--line)] px-2.5 py-1 text-sm leading-none text-[var(--text-muted)] transition-colors hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)]"
              >
                ×
              </button>
            </div>
            <ul className="divide-y divide-[var(--line)] overflow-y-auto px-5">
              {members.map((m) => (
                <li key={m.agentId}>
                  <Link
                    href={`/hq/roster/${encodeURIComponent(m.agentId)}`}
                    className="flex items-start gap-3 py-3.5"
                  >
                    <Avatar seed={m.agentId} size={40} label={m.name} />
                    <span className="flex min-w-0 flex-col leading-snug">
                      <span className="text-sm font-medium text-[var(--text-primary)]">
                        {m.name}
                        <span className="ml-2 font-normal text-[var(--text-muted)]">
                          {prettyRole(m.role)}
                        </span>
                      </span>
                      <span className="mt-0.5 text-[13px] text-[var(--text-muted)]">
                        {m.intro}
                      </span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </>
  );
}
