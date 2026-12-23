"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Avatar } from "@/components/Avatar";
import {
  crewSections,
  meetCrewSeenKey,
  shouldAutoOpenCrewIntro,
  type CrewIntro,
  type CrewSection,
} from "@/lib/meet-the-crew";
import { prettyRole } from "@/lib/roles";
import { crewToShow } from "@/lib/team-hello";

/**
 * "Meet your crew" (owner direction, Dec 16, 2026): one overlay that
 * introduces the crew in the org's real shape — a section per project
 * with that project's dedicated pod, then leadership, then the shared
 * specialists every project borrows (lib/meet-the-crew derives the
 * grouping, the names, the per-person portraits and each hello from
 * the stored records). Nobody is listed under a raw agent id, and a
 * dedicated member is never described as working across every project.
 *
 * It opens by itself exactly once per tenant per browser (a
 * localStorage seen-flag), and a "Meet the crew" pill beside the
 * presence strip reopens it any time. An empty roster renders nothing:
 * no auto-open, no pill.
 */

function sectionTitle(section: CrewSection): string {
  switch (section.kind) {
    case "project":
      return section.project;
    case "leadership":
      return "Leadership";
    case "shared":
      return "Shared specialists";
  }
}
export function MeetTheCrew({
  members,
  tenantId,
  hellos = [],
}: {
  members: CrewIntro[];
  tenantId: string | null;
  /** Recent hellos (team-presets D6): newcomers reopen the overlay. */
  hellos?: Array<{ roster_key: string; at: string }>;
}) {
  const [open, setOpen] = useState(false);
  // Who the overlay lists: everyone, or only newcomers when it reopened for them.
  const [shown, setShown] = useState<CrewIntro[]>(members);
  const [newcomers, setNewcomers] = useState(false);
  const seenKey = meetCrewSeenKey(tenantId);

  const markSeen = () => {
    try {
      window.localStorage.setItem(seenKey, new Date().toISOString());
    } catch {
      // Private browsing / storage off: the overlay just behaves like a
      // manual one — it may auto-open again next visit, never an error.
    }
  };

  // Auto-open once per tenant on the first Home load that has a crew, and
  // again when members joined since it was last seen (only them).
  useEffect(() => {
    let seenAt: string | null = null;
    try {
      seenAt = window.localStorage.getItem(seenKey);
    } catch {
      seenAt = null;
    }
    if (shouldAutoOpenCrewIntro(seenAt !== null, members.length)) {
      setShown(members);
      setOpen(true);
      markSeen();
      return;
    }
    const fresh = crewToShow(members, hellos, seenAt);
    if (seenAt !== null && fresh.length > 0) {
      setShown(fresh);
      setNewcomers(true);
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
    setShown(members);
    setNewcomers(false);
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
                  {newcomers
                    ? "New on your crew since you last looked."
                    : "A dedicated crew for each project, plus the leadership and specialists they all share — say hello."}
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
            <div className="overflow-y-auto px-5 pb-2">
              {crewSections(shown).map((section) => (
                <section
                  key={
                    section.kind === "project"
                      ? `project:${section.project}`
                      : section.kind
                  }
                >
                  <h3 className="pt-4 text-[11px] font-semibold tracking-[0.14em] text-[var(--text-muted)] uppercase">
                    {sectionTitle(section)}
                  </h3>
                  <ul className="divide-y divide-[var(--line)]">
                    {section.members.map((m) => (
                      <li key={m.agentId}>
                        <Link
                          href={`/hq/roster/${encodeURIComponent(m.agentId)}`}
                          className="flex items-start gap-3 py-3.5"
                        >
                          <Avatar
                            seed={m.agentId}
                            src={m.portrait}
                            size={40}
                            label={m.name}
                          />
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
                </section>
              ))}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
