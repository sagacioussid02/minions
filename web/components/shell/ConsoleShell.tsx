"use client";

import { UserButton } from "@clerk/nextjs";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { HeartbeatDot } from "@/components/HeartbeatDot";

// Every top-level console section, in menu order. One list, rendered on every
// /hq page by app/hq/layout.tsx (#242). "Home" is /hq, where the activity
// feed lives; there is no separate Activity page.
export const CONSOLE_NAV: ReadonlyArray<readonly [string, string]> = [
  ["/hq", "Home"],
  // #287: everything the crew is waiting on you for.
  ["/hq/decisions", "Decisions"],
  ["/hq/crew", "Crew"],
  ["/hq/sprint", "Sprint"],
  // #347: the PR list gets a named place; it was reachable only via the
  // sidebar counters. The mock's "Site" is the Sentry page below.
  ["/hq/prs", "PRs"],
  ["/hq/roster", "Roster"],
  ["/hq/meetings", "Meetings"],
  ["/hq/sentry", "Sentry"],
  ["/hq/replay", "Replay"],
];

/** The founder-only Operator page (#287). */
export const OPERATOR_NAV = ["/admin", "Operator"] as const;

export function isActive(href: string, pathname: string): boolean {
  return href === "/hq" ? pathname === "/hq" : pathname === href || pathname.startsWith(`${href}/`);
}

/** The one console header: same markup on every /hq page. */
export function ConsoleShell({ isFounder = false }: { isFounder?: boolean }) {
  const pathname = usePathname() ?? "/hq";
  // #287: the platform operator's own workflows (questions, GitHub App,
  // incidents) live on one founder-only page; /admin/* keeps it active.
  const items = isFounder ? [...CONSOLE_NAV, OPERATOR_NAV] : CONSOLE_NAV;
  return (
    <header className="sticky top-0 z-30 flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-[var(--line)] bg-[var(--bg-surface)]/95 px-5 py-2.5 backdrop-blur">
      <Link href="/hq" className="font-mono text-sm tracking-tight text-[var(--accent)]">
        ⌬ minions
      </Link>
      <nav aria-label="Console" className="flex flex-1 flex-wrap items-center gap-1">
        {items.map(([href, label]) => {
          const active = isActive(href, pathname);
          return (
            <Link
              key={href}
              href={href}
              aria-current={active ? "page" : undefined}
              className={`rounded-md px-2.5 py-1 text-xs font-medium uppercase tracking-wider transition-colors ${
                active
                  ? "bg-[var(--accent)]/10 text-[var(--text-primary)]"
                  : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              }`}
            >
              {label}
            </Link>
          );
        })}
      </nav>
      <div className="flex items-center gap-3">
        <HeartbeatDot />
        <UserButton />
      </div>
    </header>
  );
}
