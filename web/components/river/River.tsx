"use client";

import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { describe, deepLinks, eventClass, eventSummary } from "@/lib/activity-renderer";
import { eventEvidence, type EventEvidence } from "@/lib/evidence";
import { type ActivityEvent } from "@/lib/schemas";
import { prettyRole, tierFor } from "@/lib/roles";
import {
  type RitualGroup,
  type RunGroup,
  type RunsGroup,
  agentsForEvent,
  groupByRun,
  liveStartedEvents,
  rollUpRituals,
  rollUpRuns,
  runHeadline,
  runWhoLabel,
} from "@/lib/stage-grouping";
import { LocalTime } from "@/components/time/LocalTime";

type EventsResponse = { events: ActivityEvent[] };

async function fetchEvents(): Promise<EventsResponse> {
  const r = await fetch("/api/events?limit=200&window_minutes=1440", { cache: "no-store" });
  if (!r.ok) throw new Error("events fetch failed");
  return r.json();
}

export function River({
  initial,
  referenceNow,
  highlightIds,
  agentNames,
}: {
  initial: ActivityEvent[];
  referenceNow?: string;
  /**
   * Events selected by the caller get a subtle "new" highlight (#347
   * Phase 2 — Home passes the last-visit watermark). Unset everywhere
   * else (Replay passes a reference time instead), so no highlight.
   */
  highlightIds?: ReadonlySet<number>;
  /**
   * Role/agent id → display name from the roster, so run rows can name
   * their agents ("Kira") instead of only prettied roles (#347 Phase 3).
   * Home passes it; Replay doesn't, and rows fall back to prettyRole.
   */
  agentNames?: Record<string, string>;
}) {
  const labelFor = (id: string) => agentNames?.[id] ?? prettyRole(id);
  const { data } = useQuery({
    queryKey: ["events", referenceNow ?? "live"],
    queryFn: fetchEvents,
    initialData: { events: initial },
    enabled: !referenceNow,
    refetchInterval: referenceNow ? false : 20_000,
  });

  const live = useMemo(() => liveStartedEvents(data.events), [data.events]);
  const groups = useMemo(() => groupByRun(data.events), [data.events]);
  // Routine ritual rows (the hourly scrum pairs) collapse into one
  // expandable group; decisions, PRs, failures and questions never do.
  // Repeated finished runs of the same crew collapse the same way;
  // live, failed and decision-linked runs always keep their own row.
  const feed = useMemo(() => rollUpRuns(rollUpRituals(groups)), [groups]);

  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]">
      {/* #802: these feeds deliberately read different windows. Neither
          count is a tenant lifetime total; feed items are grouped records. */}
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-[var(--line)] px-4 py-2">
        <div>
          <h2 className="text-base font-medium tracking-tight">Activity</h2>
          <p className="text-xs text-[var(--text-muted)]">
            {referenceNow
              ? "Replay · 60 minutes ending at the selected replay time"
              : "Live · last 24 hours at the most recent read"}
            {" · Up to 200 event records"}
          </p>
        </div>
        <span className="text-sm text-[var(--text-muted)]">
          Showing {data.events.length} event record{data.events.length === 1 ? "" : "s"} ·{" "}
          {feed.length} feed item{feed.length === 1 ? "" : "s"} after grouping
        </span>
      </div>

      {live.length > 0 && (
        <div className="border-b border-emerald-500/30 bg-emerald-500/10 px-4 py-2">
          <div className="mb-2 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-emerald-800">
            <span className="relative inline-flex h-2 w-2">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-500/60" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
            </span>
            Now running · {live.length}
          </div>
          <ul className="space-y-1">
            {live.map((e) => (
              <LiveRow key={`live-${e.id}`} event={e} />
            ))}
          </ul>
        </div>
      )}

      <ul className="max-h-[60vh] divide-y divide-[var(--line)] overflow-y-auto">
        {groups.length === 0 && (
          <li className="px-4 py-6 text-center text-sm text-[var(--text-muted)]">
            Nothing has happened in this window.
          </li>
        )}
        {feed.map((g, i) =>
          g.kind === "single" ? (
            <ActivityRow
              key={`s-${g.event.id}`}
              event={g.event}
              isNew={highlightIds?.has(g.event.id) ?? false}
            />
          ) : g.kind === "run" ? (
            <RunRow
              key={`r-${g.run_id}-${i}`}
              group={g}
              highlightIds={highlightIds}
              labelFor={labelFor}
            />
          ) : g.kind === "runs" ? (
            <RunsRow
              key={`rs-${g.key}-${i}`}
              group={g}
              highlightIds={highlightIds}
              labelFor={labelFor}
            />
          ) : (
            <RitualRow key={`t-${g.key}-${i}`} group={g} highlightIds={highlightIds} />
          ),
        )}
      </ul>
    </div>
  );
}

function useTick(ms: number): number {
  const [now, setNow] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(id);
  }, [ms]);
  return now;
}

function LiveRow({ event }: { event: ActivityEvent }) {
  const now = useTick(15_000); // re-render every 15s so elapsed counter ticks
  const elapsedSec = Math.max(0, Math.round((now - new Date(event.ts).getTime()) / 1000));
  const elapsedLabel =
    elapsedSec < 60
      ? `${elapsedSec}s`
      : elapsedSec < 3600
        ? `${Math.floor(elapsedSec / 60)}m ${elapsedSec % 60}s`
        : `${Math.floor(elapsedSec / 3600)}h ${Math.floor((elapsedSec % 3600) / 60)}m`;
  const links = deepLinks(event);
  const crewLabel = event.crew ? prettyRole(event.crew) : "crew";
  const projectLabel = event.project ? ` @ ${event.project}` : "";
  const agents = agentsForEvent(event).map((agent) => prettyRole(agent));
  return (
    <li className="flex items-center gap-3 rounded-md bg-white/60 px-2 py-1.5 text-sm text-emerald-900">
      <span className="font-mono text-xs text-emerald-700">{elapsedLabel}</span>
      <span className="truncate">
        <span className="font-medium">{crewLabel}</span>
        {projectLabel}
        {agents.length > 0 && (
          <span className="text-emerald-700/80"> · {agents.join(", ")}</span>
        )}
      </span>
      <span className="ml-auto flex shrink-0 items-center gap-1.5">
        {links.map((l, i) =>
          l.href.startsWith("http") ? (
            <a
              key={i}
              href={l.href}
              target="_blank"
              rel="noreferrer"
              className="rounded border border-emerald-600/30 px-2 py-0.5 font-mono text-xs text-emerald-800 hover:border-emerald-600/60"
            >
              {l.label}
            </a>
          ) : (
            <a
              key={i}
              href={l.href}
              className="rounded border border-emerald-600/30 px-2 py-0.5 font-mono text-xs text-emerald-800 hover:border-emerald-600/60"
            >
              {l.label}
            </a>
          ),
        )}
      </span>
    </li>
  );
}

function ActivityRow({ event, isNew = false }: { event: ActivityEvent; isNew?: boolean }) {
  const tier = event.role ? tierFor(event.role) : "engineering";
  // Incidents get the highlighted row: a missed ritual, or a queued job that
  // failed (epic #212).
  const missedRitual =
    event.event === "ritual_missed" ||
    // RCA-2 R4: a recovered job failure is history — no incident styling.
    ((event.event === "job_dead" || event.event === "job_retrying") && !event.recovered_at) ||
    event.event === "llm_fallback" ||
    event.event === "llm_fallback_unconfigured" ||
    event.event === "notification_failed";
  const descriptionClassName =
    event.event === "crew_failed" || missedRitual
      ? "min-w-0 whitespace-pre-wrap break-words text-[var(--text-primary)]"
      : "truncate text-[var(--text-primary)]";
  const links = deepLinks(event);
  const ts = <LocalTime iso={event.ts} variant="time" seconds />;
  const evidence = eventEvidence(event);
  const text = describe(event);
  const cls = eventClass(event);
  const summary = eventSummary(event);
  return (
    <li
      className={`row-in px-4 py-2 text-sm ${
        missedRitual ? "border-l-2 border-rose-500 bg-rose-50/70" : ""
      } ${isNew && !missedRitual ? "bg-[var(--accent)]/5" : ""}`}
    >
      <div className="flex items-center gap-3">
      <span className="w-20 shrink-0 font-mono text-xs text-[var(--text-muted)]">
        {ts}
      </span>
      {isNew && (
        <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
          new
        </span>
      )}
      {cls && (
        <span
          className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${CLASS_CHIP[cls]}`}
        >
          {CLASS_LABEL[cls]}
        </span>
      )}
      <span
        className="size-1.5 shrink-0 rounded-full"
        style={{ backgroundColor: `var(--color-role-${tier})` }}
        aria-hidden
      />
      <span className={descriptionClassName}>{text}</span>
      <span className="ml-auto flex shrink-0 items-center gap-1.5">
        {links.map((l, i) =>
          l.href.startsWith("http") ? (
            <a
              key={i}
              href={l.href}
              target="_blank"
              rel="noreferrer"
              className="rounded border border-[var(--line)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/40 hover:text-[var(--text-primary)]"
            >
              {l.label}
            </a>
          ) : (
            <a
              key={i}
              href={l.href}
              className="rounded border border-[var(--line)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/40 hover:text-[var(--text-primary)]"
            >
              {l.label}
            </a>
          ),
        )}
      </span>
      </div>
      {summary && summary !== text && (
        <p
          className="ml-24 mt-0.5 truncate text-xs text-[var(--text-muted)]"
          title={summary}
        >
          {summary}
        </p>
      )}
      {evidence && <EvidencePanel evidence={evidence} />}
    </li>
  );
}

const CLASS_LABEL: Record<string, string> = {
  decision: "Decision",
  question: "Question",
  pr: "Pull request",
  failure: "Failed",
};

const CLASS_CHIP: Record<string, string> = {
  decision: "border-[var(--accent)]/40 text-[var(--accent)]",
  question: "border-amber-400/50 text-amber-700",
  pr: "border-emerald-500/40 text-emerald-700",
  failure: "border-rose-400/50 text-rose-700",
};

/**
 * "Show me why" (#347 Phase 2): the evidence behind a feed claim, derived
 * by lib/evidence.ts from the event row itself. What the payload does not
 * carry is listed as missing — the gap is shown, never filled in.
 */
function EvidencePanel({ evidence }: { evidence: EventEvidence }) {
  return (
    <details className="group ml-24 mt-1">
      <summary className="cursor-pointer text-[11px] font-medium text-[var(--text-muted)] hover:text-[var(--accent)]">
        Show me why
      </summary>
      <div className="mt-1.5 rounded-md border border-[var(--line)] bg-[var(--bg-elevated)]/60 px-3 py-2">
        <div className="text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
          {evidence.title}
        </div>
        {evidence.items.length > 0 && (
          <dl className="mt-1 flex flex-col gap-1">
            {evidence.items.map((item, i) => (
              <div key={i} className="flex gap-2 text-xs">
                <dt className="w-24 shrink-0 text-[var(--text-muted)]">{item.label}</dt>
                <dd className="min-w-0 whitespace-pre-wrap break-words text-[var(--text-primary)]">
                  {item.href ? (
                    <a
                      href={item.href}
                      {...(item.href.startsWith("http")
                        ? { target: "_blank", rel: "noreferrer" }
                        : {})}
                      className="text-[var(--accent)] hover:underline"
                    >
                      {item.value}
                    </a>
                  ) : (
                    item.value
                  )}
                </dd>
              </div>
            ))}
          </dl>
        )}
        {evidence.missing.length > 0 && (
          <p className="mt-1.5 text-xs text-[var(--text-muted)]">
            Not recorded: {evidence.missing.join("; ")}.
          </p>
        )}
      </div>
    </details>
  );
}

function RunRow({
  group,
  highlightIds,
  labelFor,
}: {
  group: RunGroup;
  highlightIds?: ReadonlySet<number>;
  /** Agent/crew id → the label the owner knows it by (display name, else prettied role). */
  labelFor: (id: string) => string;
}) {
  const [open, setOpen] = useState(false);
  const tier = group.role ? tierFor(group.role) : "engineering";
  const ts = <LocalTime iso={group.endTs} variant="time" seconds />;
  const headline = runHeadline(group, { labelFor });
  const hasNew =
    group.events.some((e) => highlightIds?.has(e.id) ?? false);

  return (
    <li className={`row-in ${hasNew ? "bg-[var(--accent)]/5" : ""}`}>
      <div className="flex w-full items-center">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex min-w-0 flex-1 items-center gap-3 px-4 py-2 text-left text-sm hover:bg-[var(--bg-elevated)]/40"
        >
          <span className="w-20 shrink-0 font-mono text-xs text-[var(--text-muted)]">
            {ts}
          </span>
          <span
            className="size-1.5 shrink-0 rounded-full"
            style={{ backgroundColor: `var(--color-role-${tier})` }}
            aria-hidden
          />
          <span className="truncate text-[var(--text-primary)]" title={headline.text}>
            {headline.text}
          </span>
          {hasNew && (
            <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
              new
            </span>
          )}
          <span className="ml-auto flex shrink-0 items-center gap-1.5">
            <span className="rounded bg-[var(--bg-elevated)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)]">
              {group.events.length} events
            </span>
            <span
              className="font-mono text-xs text-[var(--text-muted)] transition-transform"
              style={{ transform: open ? "rotate(90deg)" : "none" }}
            >
              ▸
            </span>
          </span>
        </button>
        {headline.decisionId && (
          <a
            href={`/hq/decisions/${headline.decisionId}`}
            className="mr-4 shrink-0 rounded border border-[var(--line)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/40 hover:text-[var(--text-primary)]"
          >
            Decision
          </a>
        )}
      </div>
      {group.failed && group.events
        .filter((event) => event.event === "crew_failed" && event.error)
        .map((event) => (
          <div key={`error-${event.id}`} className="whitespace-pre-wrap break-words px-4 pb-2 text-sm text-rose-900">
            {event.error}
          </div>
        ))}
      {open && (
        <ul className="border-t border-[var(--line)] bg-[var(--bg-elevated)]/30">
          {group.events.map((e) => (
            <ActivityRow
              key={`nest-${e.id}`}
              event={e}
              isNew={highlightIds?.has(e.id) ?? false}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/**
 * A run of repeated finished runs (#347 Phase 3): the same crew ran the
 * same kind of work several times in a row, so the feed shows one line —
 * who ran, how many times, when the latest finished — expanding to the
 * individual run rows. Only rollUpRuns' plain finished runs land here;
 * live, failed and decision-linked runs keep their own rows above.
 */
function RunsRow({
  group,
  highlightIds,
  labelFor,
}: {
  group: RunsGroup;
  highlightIds?: ReadonlySet<number>;
  labelFor: (id: string) => string;
}) {
  const [open, setOpen] = useState(false);
  const first = group.groups[0];
  const tier = first.role ? tierFor(first.role) : "engineering";
  const ts = <LocalTime iso={group.endTs} variant="time" seconds />;
  const latest = <LocalTime iso={group.endTs} variant="time" />;
  const who = runWhoLabel(first, labelFor);
  const eventCount = group.groups.reduce((n, g) => n + g.events.length, 0);
  const hasNew =
    group.groups.some((g) => g.events.some((e) => highlightIds?.has(e.id) ?? false));

  return (
    <li className={`row-in ${hasNew ? "bg-[var(--accent)]/5" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-4 py-2 text-left text-sm hover:bg-[var(--bg-elevated)]/40"
      >
        <span className="w-20 shrink-0 font-mono text-xs text-[var(--text-muted)]">
          {ts}
        </span>
        <span
          className="size-1.5 shrink-0 rounded-full"
          style={{ backgroundColor: `var(--color-role-${tier})` }}
          aria-hidden
        />
        <span className="truncate text-[var(--text-muted)]">
          <span className="font-medium text-[var(--text-primary)]">
            {who}
            {group.project ? ` @ ${group.project}` : ""} ran {group.runs}{" "}
            time{group.runs === 1 ? "" : "s"}
          </span>{" "}
          · latest {latest}
        </span>
        {hasNew && (
          <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
            new
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          <span className="rounded bg-[var(--bg-elevated)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)]">
            {eventCount} events
          </span>
          <span
            className="font-mono text-xs text-[var(--text-muted)] transition-transform"
            style={{ transform: open ? "rotate(90deg)" : "none" }}
          >
            ▸
          </span>
        </span>
      </button>
      {open && (
        <ul className="border-t border-[var(--line)] bg-[var(--bg-elevated)]/30">
          {group.groups.map((g) => (
            <RunRow
              key={`nest-${g.run_id}`}
              group={g}
              highlightIds={highlightIds}
              labelFor={labelFor}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/**
 * A run of routine ritual rows (#347 Phase 3): the hourly scrum pairs
 * collapse into one line that says how often the ritual ran and what the
 * latest one reported, expanding to the individual rows. Only
 * rollUpRituals' ritual-keyed events ever land here — decisions, PRs,
 * failures and questions keep their own rows.
 */
function RitualRow({
  group,
  highlightIds,
}: {
  group: RitualGroup;
  highlightIds?: ReadonlySet<number>;
}) {
  const [open, setOpen] = useState(false);
  const first = group.events[0];
  const tier = first.role ? tierFor(first.role) : "engineering";
  const ts = <LocalTime iso={group.endTs} variant="time" seconds />;
  const from = <LocalTime iso={group.startTs} variant="time" />;
  const hasNew =
    group.events.some((e) => highlightIds?.has(e.id) ?? false);
  // The newest row of a pair is the job's "done" row, which carries no
  // summary — the latest summary is the first one any row in the group has.
  const latestSummary = group.events.map((e) => eventSummary(e)).find(Boolean) ?? null;

  return (
    <li className={`row-in ${hasNew ? "bg-[var(--accent)]/5" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-4 py-2 text-left text-sm hover:bg-[var(--bg-elevated)]/40"
      >
        <span className="w-20 shrink-0 font-mono text-xs text-[var(--text-muted)]">
          {ts}
        </span>
        <span
          className="size-1.5 shrink-0 rounded-full"
          style={{ backgroundColor: `var(--color-role-${tier})` }}
          aria-hidden
        />
        <span className="truncate text-[var(--text-muted)]">
          <span className="font-medium text-[var(--text-primary)]">
            {group.label}
            {group.project ? ` @ ${group.project}` : ""} ran {group.runs}{" "}
            time{group.runs === 1 ? "" : "s"}
          </span>{" "}
          · since {from}
          {latestSummary && (
            <span title={latestSummary}> · latest: {latestSummary}</span>
          )}
        </span>
        {hasNew && (
          <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
            new
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          <span className="rounded bg-[var(--bg-elevated)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)]">
            {group.events.length} events
          </span>
          <span
            className="font-mono text-xs text-[var(--text-muted)] transition-transform"
            style={{ transform: open ? "rotate(90deg)" : "none" }}
          >
            ▸
          </span>
        </span>
      </button>
      {open && (
        <ul className="border-t border-[var(--line)] bg-[var(--bg-elevated)]/30">
          {group.events.map((e) => (
            <ActivityRow
              key={`nest-${e.id}`}
              event={e}
              isNew={highlightIds?.has(e.id) ?? false}
            />
          ))}
        </ul>
      )}
    </li>
  );
}
