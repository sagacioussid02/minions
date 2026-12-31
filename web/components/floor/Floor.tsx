"use client";

import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { type AgentMemory, type AgentState } from "@/lib/schemas";
import { agentSeedFor, iconFor, prettyRole, roleShortLabel } from "@/lib/roles";
import { colorFor, registerProjects } from "@/lib/project-color";
import { vitalityFromAge } from "@/lib/recency";
import { computePoolCapacity } from "@/lib/pools";
import { agentHasRecordedWork, applyPresenceOverlay } from "@/lib/lively-home";
import {
  AUDIT_ROLES,
  DELIVERY_POOL_ROLES,
  EXECUTIVE_ROLES,
  SPECIALIST_ROLES,
  buildRosterCapacity,
  countSeats,
  type RosterCapacity,
} from "@/lib/roster-capacity";
import { PoolCapacitySummary } from "@/components/floor/PoolCapacitySummary";
import { usePresenceFeed } from "@/lib/presence/use-presence-feed";
import { Avatar } from "@/components/Avatar";
import { formatDistanceToNowStrict } from "date-fns";
import { eventPhrase } from "@/lib/vocabulary";
import { WorkList } from "@/components/agents/WorkList";
import type { WorkLine } from "@/lib/agent-work";

type AgentsResponse = { agents: AgentState[] };
type LearnedFact = { fact: string; kind: string; confidence: "high" | "medium" | "low" };
type MemoryResponse = { memory: AgentMemory[]; learned?: LearnedFact[]; work?: WorkLine[] | null };

const TREE_LEVELS = [
  {
    key: "pod",
    label: "Project Pod",
    roles: ["product_owner", "manager", "tech_team_lead"],
  },
  {
    key: "borrowed",
    label: "Borrowed Specialists",
    roles: [
      "principal_engineer",
      "team_architect",
      "cloud_devops",
      "senior_devops",
      "devsecops",
      "security_champion",
      "qa_engineer",
    ],
  },
  {
    key: "delivery",
    label: "Assigned Delivery",
    roles: ["senior_engineer", "engineer", "intern", "data_engineer", "documentation_engineer"],
  },
  {
    key: "guardrails",
    label: "Audit + Guardrails",
    roles: [
      "chief_auditor",
      "process_auditor",
      "code_auditor",
      "cost_auditor",
      "devils_advocate",
      "test_architect",
    ],
  },
];

/** Avatar mood for a live-presence status (running/blocked/reviewing/assigned/available). */
function moodForStatus(status: AgentState["status"]): "active" | "leisure" | "idle" {
  switch (status) {
    case "running":
      return "active";
    case "blocked":
    case "reviewing":
    case "assigned":
      return "leisure";
    default:
      return "idle";
  }
}

/** Card state label for a live-presence status. */
function labelForStatus(status: AgentState["status"]): string {
  switch (status) {
    case "running":
      return "working";
    case "blocked":
      return "blocked";
    case "reviewing":
      return "reviewing";
    case "assigned":
      return "assigned";
    default:
      return "available";
  }
}

async function fetchAgents(): Promise<AgentsResponse> {
  const r = await fetch("/api/agents", { cache: "no-store" });
  if (!r.ok) throw new Error("agents fetch failed");
  return r.json();
}

async function fetchMemory(agentId: string, includeCold: boolean): Promise<MemoryResponse> {
  const params = new URLSearchParams();
  if (includeCold) params.set("include_cold", "true");
  const suffix = params.toString() ? `?${params.toString()}` : "";
  const r = await fetch(`/api/agent-memory/${encodeURIComponent(agentId)}${suffix}`, {
    cache: "no-store",
  });
  if (!r.ok) throw new Error("agent memory fetch failed");
  return r.json();
}

/**
 * `referenceNow` — when set, the Floor renders relative to this point in
 * time instead of `Date.now()`. Used by /replay so agent vitality reflects
 * the state at the scrubbed moment, not now.
 *
 * When `referenceNow` is set, polling is disabled (replay snapshots are
 * static — re-fetch only when the URL changes, handled at page level).
 */
export function Floor({
  initial,
  referenceNow,
}: {
  initial: AgentState[];
  referenceNow?: string;
}) {
  const [selected, setSelected] = useState<AgentState | null>(null);
  const [spotlightAgentId, setSpotlightAgentId] = useState<string | null>(null);
  const [selectedProject, setSelectedProject] = useState<string | null>(null);
  const [showAllProjects, setShowAllProjects] = useState(false);
  const [showShared, setShowShared] = useState(false);
  const { data, dataUpdatedAt } = useQuery({
    queryKey: ["agents", referenceNow ?? "live"],
    queryFn: fetchAgents,
    initialData: { agents: initial },
    enabled: !referenceNow,
    refetchInterval: referenceNow ? false : 30_000,
  });

  // Presence deltas patch status/detail/in_flight between the 3s polls above
  // — replay mode (referenceNow set) has no live SSE signal to overlay.
  // dataUpdatedAt fences the overlay (#797 r4): a patch received before
  // the latest poll was fetched is already in that snapshot and must
  // not overwrite it.
  const presence = usePresenceFeed(!referenceNow);
  const agents = useMemo(
    () => applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt),
    [data.agents, presence.byId, dataUpdatedAt],
  );
  // Capacity and loan recommendations read the POLLED snapshot alone
  // (#797 r5, Dot r4 HOLD): the SSE feed stamps patches at client
  // receipt, not at server observation, so a delayed or buffered frame
  // can arrive after a newer poll and still carry an older observation
  // — receipt order is not freshness, and no fence on receipt time can
  // prove it. The overlay therefore stays provisional DISPLAY (cards,
  // dots, project groups below); every number that offers a person —
  // bench capacity, pool capacity, the allocation readout — is
  // computed from `data.agents`, the one authoritative snapshot, so a
  // reordered SSE frame can never create or erase a loan offer.
  const refMs = referenceNow ? new Date(referenceNow).getTime() : null;

  useEffect(() => {
    function onSpotlight(event: Event) {
      const detail = (event as CustomEvent<{ agentId: string | null }>).detail;
      setSpotlightAgentId(detail?.agentId ?? null);
    }
    window.addEventListener("minions:spotlight", onSpotlight);
    return () => window.removeEventListener("minions:spotlight", onSpotlight);
  }, []);

  const byProject = useMemo(() => {
    const groups = new Map<string, AgentState[]>();
    for (const a of agents) {
      const key = a.project ?? "Shared";
      const arr = groups.get(key) ?? [];
      arr.push(a);
      groups.set(key, arr);
    }
    registerProjects([...groups.keys()].filter((k) => k !== "Shared"));
    return [...groups.entries()].sort(([a], [b]) => {
      if (a === "Shared") return 1;
      if (b === "Shared") return -1;
      return a.localeCompare(b);
    });
  }, [agents]);
  const projectGroups = byProject.filter(([project]) => project !== "Shared");
  const sharedGroup = byProject.find(([project]) => project === "Shared") ?? null;
  const sharedMembers = sharedGroup?.[1] ?? [];
  const activeProject = selectedProject ?? projectGroups[0]?.[0] ?? null;
  const visibleProjects = showAllProjects
    ? projectGroups
    : projectGroups.filter(([project]) => project === activeProject);
  const capacity = useMemo(
    () => buildRosterCapacity(data.agents, agentHasRecordedWork),
    [data.agents],
  );
  const poolCapacity = useMemo(() => computePoolCapacity(data.agents), [data.agents]);
  const recommendations = useMemo(
    () => buildAllocationRecommendations(data.agents, capacity),
    [data.agents, capacity],
  );

  if (agents.length === 0) {
    return (
      <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-8 text-center text-[var(--text-muted)]">
        No agents recorded yet. They will appear here once any project sees its
        first activity event.
      </div>
    );
  }

  return (
    <>
      <div className="rounded-2xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4 shadow-sm">
        <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <h2 className="text-base font-semibold tracking-tight">Shared company bench</h2>
            <p className="text-sm text-[var(--text-muted)]">
              Senior leaders and specialists span the portfolio. Project pods borrow capacity as work becomes active.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                showAllProjects
                  ? "border-[var(--accent)] bg-sky-50 text-[var(--accent)]"
                  : "border-[var(--line)] bg-white text-[var(--text-muted)] hover:border-[var(--accent)]"
              }`}
              onClick={() => setShowAllProjects((value) => !value)}
            >
              {showAllProjects ? "Focused project" : "All projects"}
            </button>
            {sharedGroup && (
              <button
                type="button"
                className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                  showShared
                    ? "border-[var(--accent)] bg-sky-50 text-[var(--accent)]"
                    : "border-[var(--line)] bg-white text-[var(--text-muted)] hover:border-[var(--accent)]"
                }`}
                onClick={() => setShowShared((value) => !value)}
              >
                {showShared ? "Hide detailed bench" : "Detailed bench"}
              </button>
            )}
          </div>
        </div>
        <p className="mb-3 text-xs text-[var(--text-muted)]">
          Counts and loan offers come from the last refreshed snapshot; card
          status is a live signal (provisional) and can run ahead of it.
        </p>
        <CapacitySummary capacity={capacity} />
        <PoolCapacitySummary capacity={poolCapacity} />
        <AllocationRecommendations items={recommendations} />
        {sharedMembers.length > 0 && (
          <SharedBench members={sharedMembers} refMs={refMs} onSelect={setSelected} />
        )}
      </div>

      <div id="pods" className="scroll-mt-20 rounded-2xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4 shadow-sm">
        <div className="mb-3 flex flex-col gap-1">
          <h2 className="text-base font-semibold tracking-tight">Project pods</h2>
          <p className="text-sm text-[var(--text-muted)]">
            Each pod stays small: owner, manager, lead, plus borrowed contributors when the work needs them.
          </p>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {projectGroups.map(([project, members]) => (
            <ProjectTile
              key={project}
              project={project}
              members={members}
              selected={project === activeProject && !showAllProjects}
              onClick={() => {
                setSelectedProject(project);
                setShowAllProjects(false);
              }}
            />
          ))}
        </div>
      </div>

      <div className={`grid grid-cols-1 gap-4 ${showAllProjects ? "2xl:grid-cols-2" : ""}`}>
        {visibleProjects.map(([project, members]) => (
          <ProjectFloor
            key={project}
            project={project}
            members={members}
            refMs={refMs}
            onSelect={setSelected}
            spotlightAgentId={spotlightAgentId}
          />
        ))}
        {showShared && sharedGroup && (
          <ProjectFloor
            project="Shared Bench Detail"
            members={sharedGroup[1]}
            refMs={refMs}
            onSelect={setSelected}
            spotlightAgentId={spotlightAgentId}
          />
        )}
      </div>
      {selected && (
        <AgentInspector
          agent={selected}
          refMs={refMs}
          onClose={() => setSelected(null)}
        />
      )}
    </>
  );
}

function CapacitySummary({ capacity }: { capacity: RosterCapacity[] }) {
  const labels: Record<string, string> = {
    executive: "Executive",
    specialist: "Specialists",
    delivery: "Engineering pool",
    audit: "Audit guardrails",
    // Roles in no known pool: counted honestly, never as delivery.
    unknown: "Other roles",
  };
  return (
    <div className="mb-4 grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-4">
      {capacity.map((item) => (
        <div key={item.bucket} className="rounded-xl border border-[var(--line)] bg-white/70 p-3">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {labels[item.bucket] ?? item.bucket}
          </div>
          {/* Live dimension: busy right now (authoritative status plus
              active evidence), of the bucket's members. */}
          <div className="mt-1 flex items-end justify-between gap-2">
            <div className="text-xl font-semibold text-[var(--text-primary)]">
              {item.assigned}/{item.total}
            </div>
            <div className="text-right text-xs text-[var(--text-muted)]">
              <div>{item.available} available now</div>
              {/* Reservation split (#797 r4): available is not the same
                  as loanable — a free member holding a pod seat is
                  reserved to that project, so the two are labelled
                  apart and only the loanable count feeds the readout. */}
              <div>
                {item.loanable} loanable · {item.reserved} pod-reserved
              </div>
            </div>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full rounded-full bg-[var(--accent)]"
              style={{ width: `${item.total > 0 ? (item.assigned / item.total) * 100 : 0}%` }}
            />
          </div>
          {/* Directory dimension: the #791 history split, on the same total. */}
          <div className="mt-2 text-xs text-[var(--text-muted)]">
            {item.acted} with recorded work · {item.dormant} yet to act
          </div>
        </div>
      ))}
    </div>
  );
}

function buildAllocationRecommendations(
  agents: AgentState[],
  capacity: RosterCapacity[],
): string[] {
  const delivery = capacity.find((item) => item.bucket === "delivery");
  const specialist = capacity.find((item) => item.bucket === "specialist");
  const projectActivity = new Map<string, number>();
  for (const agent of agents) {
    if (!agent.project || !agent.last_event_at) continue;
    const ts = new Date(agent.last_event_at).getTime();
    if (Number.isNaN(ts)) continue;
    projectActivity.set(agent.project, Math.max(projectActivity.get(agent.project) ?? 0, ts));
  }
  const activeProject = [...projectActivity.entries()].sort((a, b) => b[1] - a[1])[0]?.[0];
  const items: string[] = [];
  // Loans are offered only from the loanable count (#797 r4): a member
  // who is free but holds a pod seat is reserved to that project, and a
  // member whose authoritative status is busy is not free at all — the
  // old readout counted both as loanable and contradicted the bench.
  if (delivery && delivery.loanable > 0) {
    items.push(
      activeProject
        ? `${delivery.loanable} delivery crew member${delivery.loanable === 1 ? "" : "s"} can be loaned into ${activeProject} or the next approved sprint item.`
        : `${delivery.loanable} delivery crew member${delivery.loanable === 1 ? "" : "s"} are available for the next approved sprint item.`,
    );
  } else if (delivery && delivery.available > 0) {
    items.push(
      `${delivery.available} delivery crew member${delivery.available === 1 ? "" : "s"} are free right now but reserved to their project pods — not loanable.`,
    );
  }
  if (specialist && specialist.loanable > 0) {
    items.push(
      `${specialist.loanable} senior specialist crew member${specialist.loanable === 1 ? "" : "s"} can cover architecture, deployment, QA, or security investigations across projects.`,
    );
  } else if (specialist && specialist.available > 0 && items.length === 0) {
    items.push(
      `${specialist.available} senior specialist crew member${specialist.available === 1 ? "" : "s"} are free right now but reserved to their project pods — not loanable.`,
    );
  }
  if (items.length === 0) {
    items.push("All visible capacity is currently assigned or monitoring active work.");
  }
  return items.slice(0, 2);
}

function AllocationRecommendations({ items }: { items: string[] }) {
  return (
    <div className="mb-4 rounded-xl border border-[var(--line)] bg-white/70 p-3">
      <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
        Allocation readout
      </div>
      <div className="mt-2 grid gap-1.5 md:grid-cols-2">
        {items.map((item) => (
          <div key={item} className="rounded-lg bg-[var(--bg-surface)] px-3 py-2 text-sm leading-5 text-[var(--text-primary)]">
            {item}
          </div>
        ))}
      </div>
    </div>
  );
}

function SharedBench({
  members,
  refMs,
  onSelect,
}: {
  members: AgentState[];
  refMs: number | null;
  onSelect: (agent: AgentState) => void;
}) {
  const visible = members
    .filter((agent) => !AUDIT_ROLES.has(agent.role))
    .sort((a, b) => sharedSort(a.role) - sharedSort(b.role));
  return (
    <div className="grid grid-cols-1 gap-2 lg:grid-cols-2 2xl:grid-cols-4">
      {visible.map((agent) => (
        <BenchCard key={agent.id} agent={agent} refMs={refMs} onSelect={onSelect} />
      ))}
    </div>
  );
}

function sharedSort(role: string): number {
  if (EXECUTIVE_ROLES.has(role)) return 0;
  if (SPECIALIST_ROLES.has(role)) return 1;
  if (DELIVERY_POOL_ROLES.has(role)) return 2;
  return 3;
}

function BenchCard({
  agent,
  refMs,
  onSelect,
}: {
  agent: AgentState;
  refMs: number | null;
  onSelect: (agent: AgentState) => void;
}) {
  const roleTierColor = `var(--color-role-${agent.role_tier})`;
  const liveNowMs = useCurrentTime(refMs === null);
  const ageMinutes = agent.last_event_at
    ? Math.max(0, ((refMs ?? liveNowMs) - new Date(agent.last_event_at).getTime()) / 60_000)
    : null;
  const vitality = vitalityFromAge(ageMinutes);
  const state = labelForStatus(agent.status);
  return (
    <button
      type="button"
      onClick={() => onSelect(agent)}
      className="rounded-xl border border-[var(--line)] bg-white/75 p-3 text-left transition hover:-translate-y-0.5 hover:border-[var(--accent)]/50 hover:shadow-sm"
      style={{ opacity: vitality.brightness, filter: vitality.filter }}
    >
      <div className="flex items-center gap-3">
        <Avatar
          seed={agentSeedFor(agent.role, agent.project)}
          size={40}
          ring={agent.in_flight ? roleTierColor : undefined}
          mood={agent.in_flight ? "active" : "idle"}
        />
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold text-[var(--text-primary)]">
            {agent.display_name?.trim() || roleShortLabel(agent.role)}
          </div>
          <div className="truncate text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
            {roleShortLabel(agent.role)}
          </div>
          <div className="text-xs text-[var(--text-muted)]">
            {agent.seats > 1 ? `${agent.seats} seats · ` : ""}{state}
          </div>
        </div>
      </div>
      {agent.last_error ? (
        <div className="whitespace-pre-wrap break-words rounded border border-rose-500/50 bg-rose-500/10 px-2 py-1.5 text-xs text-rose-900">
          Failed: {agent.last_error}
        </div>
      ) : agent.live_run ? (
        <div
          className="mt-2 truncate rounded border border-emerald-500/50 bg-emerald-500/15 px-2 py-1 text-xs text-emerald-900"
          title={agent.live_run.decision_summary ?? agent.live_run.crew}
        >
          <span className="inline-flex items-center gap-1.5">
            <span className="relative inline-flex h-1.5 w-1.5">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-500/70" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-emerald-500" />
            </span>
            working on:{" "}
            {agent.live_run.decision_summary ?? `${prettyRole(agent.live_run.crew)} run`}
          </span>
        </div>
      ) : (
        <div className="mt-2 truncate rounded bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--text-muted)]">
          {agent.last_output ?? "Ready to be assigned across projects"}
        </div>
      )}
    </button>
  );
}

function ProjectTile({
  project,
  members,
  selected,
  onClick,
}: {
  project: string;
  members: AgentState[];
  selected: boolean;
  onClick: () => void;
}) {
  const color = colorFor(project === "Shared" ? null : project);
  const seats = countSeats(members);
  const newest = members
    .map((agent) => (agent.last_event_at ? new Date(agent.last_event_at).getTime() : null))
    .filter((value): value is number => value !== null)
    .sort((a, b) => b - a)[0];
  // Pod seats against the pod's own occupancy predicate (Claude/Dot
  // HOLD on #797): a member of this pod — a project row — or work in
  // flight counts toward the tile's "assigned now", so the tile never
  // says "ready" for a pod whose members the bench shows as holding
  // seats. This is pod occupancy, a different question from bench
  // availability: buildRosterCapacity derives available/loanable from
  // the authoritative status (a status-busy shared member is not
  // loanable), while the tile only ever sees this pod's own rows.
  const active = countSeats(
    members.filter((agent) => agent.project || agent.in_flight),
  );
  const failure = members
    .filter((agent) => agent.last_error)
    .sort((a, b) => (b.last_event_at ?? "").localeCompare(a.last_event_at ?? ""))[0];
  const label = newest
    ? formatDistanceToNowStrict(new Date(newest), { addSuffix: true })
    : "no activity yet";

  return (
    <button
      type="button"
      className={`rounded-xl border px-4 py-3 text-left transition hover:-translate-y-0.5 hover:shadow-sm ${
        selected
          ? "border-[var(--accent)] bg-sky-50"
          : "border-[var(--line)] bg-white/75 hover:border-[var(--accent)]/50"
      }`}
      onClick={onClick}
    >
      <div className="flex items-center gap-2">
        <span className="size-2.5 rounded-full" style={{ backgroundColor: color }} />
        <span className="truncate text-base font-semibold">{project}</span>
      </div>
      <div className="mt-2 text-sm text-[var(--text-muted)]">
        {seats} pod seat{seats === 1 ? "" : "s"} · {active > 0 ? `${active} assigned now` : "ready"}
      </div>
      <div className="mt-1 truncate text-xs text-[var(--text-muted)]">{label}</div>
      {failure?.last_error && (
        <div className="mt-2 whitespace-pre-wrap break-words text-xs text-rose-900">
          Failed: {failure.last_error}
        </div>
      )}
    </button>
  );
}

function ProjectFloor({
  project,
  members,
  refMs,
  onSelect,
  spotlightAgentId,
}: {
  project: string;
  members: AgentState[];
  refMs: number | null;
  onSelect: (agent: AgentState) => void;
  spotlightAgentId: string | null;
}) {
  const color = colorFor(project === "Shared" ? null : project);
  const byLevel = useMemo(() => {
    const used = new Set<string>();
    const levels = TREE_LEVELS.map((level) => {
      const list = members
        .filter((agent) => level.roles.includes(agent.role))
        .sort((a, b) => level.roles.indexOf(a.role) - level.roles.indexOf(b.role));
      for (const agent of list) used.add(agent.id);
      return { ...level, members: list };
    });
    const overflow = members.filter((agent) => !used.has(agent.id));
    if (overflow.length > 0) {
      levels.push({
        key: "extended",
        label: "Extended Crew",
        roles: overflow.map((agent) => agent.role),
        members: overflow,
      });
    }
    return levels.filter((level) => level.members.length > 0);
  }, [members]);

  // Project-level summary line: "AaaG · 7 seats · last active 3h ago"
  const newest = useMemo(() => {
    const times = members
      .map((m) => (m.last_event_at ? new Date(m.last_event_at).getTime() : null))
      .filter((t): t is number => t !== null);
    return times.length ? Math.max(...times) : null;
  }, [members]);
  const newestLabel = newest
    ? formatDistanceToNowStrict(new Date(newest), { addSuffix: true })
    : "no recorded activity";
  const seats = countSeats(members);

  return (
    <section
      className="relative overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--bg-surface)] p-4 shadow-sm xl:p-5"
      style={{
        backgroundImage:
          "linear-gradient(var(--line) 1px, transparent 1px), linear-gradient(90deg, var(--line) 1px, transparent 1px), radial-gradient(circle at top left, color-mix(in srgb, var(--accent) 12%, transparent), transparent 36%)",
        backgroundSize: "32px 32px",
        backgroundPosition: "-1px -1px",
      }}
    >
      <header className="mb-4 flex flex-wrap items-baseline gap-2">
        <span
          className="inline-block size-2.5 rounded-full"
          style={{ backgroundColor: color }}
          aria-hidden
        />
        <h2 className="text-xl font-semibold tracking-tight">{project}</h2>
        <span className="ml-2 text-sm text-[var(--text-muted)]">
          {seats} seat{seats === 1 ? "" : "s"} · last active {newestLabel}
        </span>
      </header>

      <div className="org-tree org-tree-horizontal">
        {byLevel.map((level, index) => (
          <TreeLevel
            key={level.key}
            label={level.label}
            agents={level.members}
            projectColor={color}
            refMs={refMs}
            isLast={index === byLevel.length - 1}
            onSelect={onSelect}
            spotlightAgentId={spotlightAgentId}
          />
        ))}
      </div>
    </section>
  );
}

function TreeLevel({
  label,
  agents,
  projectColor,
  refMs,
  isLast,
  onSelect,
  spotlightAgentId,
}: {
  label: string;
  agents: AgentState[];
  projectColor: string;
  refMs: number | null;
  isLast: boolean;
  onSelect: (agent: AgentState) => void;
  spotlightAgentId: string | null;
}) {
  return (
    <div className="tree-column relative flex min-w-0 flex-col items-center rounded-xl border border-[var(--line)] bg-white/65 px-3 py-3">
      <div className="mb-3 max-w-full rounded-full border border-[var(--line)] bg-white/90 px-3 py-1.5 text-center text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
        {label}
      </div>
      <div className="grid w-full grid-cols-1 gap-2">
        {agents.map((agent) => (
          <AgentCard
            key={agent.id}
            agent={agent}
            projectColor={projectColor}
            refMs={refMs}
            onSelect={onSelect}
            spotlighted={spotlightAgentId === agent.id}
          />
        ))}
      </div>
      {!isLast && (
        <span
          className="tree-connector pointer-events-none absolute top-1/2 -right-4 hidden h-px w-8"
          style={{
            background:
              "linear-gradient(to right, color-mix(in srgb, var(--accent) 60%, transparent), var(--line))",
          }}
          aria-hidden
        />
      )}
    </div>
  );
}

function AgentCard({
  agent,
  projectColor,
  refMs,
  onSelect,
  spotlighted,
}: {
  agent: AgentState;
  projectColor: string;
  refMs: number | null;
  onSelect: (agent: AgentState) => void;
  spotlighted: boolean;
}) {
  const errored = agent.errored;
  const liveNowMs = useCurrentTime(refMs === null);

  // When refMs is set (replay mode), compute age relative to it; otherwise
  // use the live clock from recency.ts.
  const ageMinutes = useMemo(() => {
    if (!agent.last_event_at) return null;
    const eventMs = new Date(agent.last_event_at).getTime();
    if (isNaN(eventMs)) return null;
    const refClock = refMs ?? liveNowMs;
    return Math.max(0, (refClock - eventMs) / 60_000);
  }, [agent.last_event_at, liveNowMs, refMs]);

  const vitality = vitalityFromAge(ageMinutes);

  const ageLabel = agent.last_event_at
    ? formatDistanceToNowStrict(new Date(agent.last_event_at), {
        addSuffix: true,
        ...(refMs ? { now: new Date(refMs) } : {}),
      })
    : "—";

  const roleTierColor = `var(--color-role-${agent.role_tier})`;

  const cardStyle: React.CSSProperties = {
    filter: errored ? undefined : vitality.filter,
    opacity: errored ? 1 : vitality.brightness,
    borderColor: errored ? "var(--state-danger)" : undefined,
    transition: "filter 600ms ease, opacity 600ms ease",
  };

  const fallbackName = prettyRole(agent.role).split(" ")[0]; // "Engineer", "Manager"
  const displayName = agent.display_name?.trim() || fallbackName;
  const mood = moodForStatus(agent.status);
  const stateLabel = labelForStatus(agent.status);

  return (
    <button
      type="button"
      className={`group relative flex min-h-[142px] w-full flex-col gap-2 rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] px-3 py-3 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-[var(--accent)]/50 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-[var(--accent)]/40 ${vitality.level === "live" ? "" : "breathe"} ${spotlighted ? "agent-spotlight" : ""}`}
      style={cardStyle}
      title={agent.last_event ?? agent.role}
      onClick={() => onSelect(agent)}
    >
      <div className="flex flex-col items-center gap-2 text-center">
        <div className={`relative ${vitality.showPulse ? "pulse-halo" : ""}`}>
          <Avatar
            seed={agentSeedFor(agent.role, agent.project)}
            size={56}
            ring={vitality.showPulse ? roleTierColor : undefined}
            mood={mood}
          />
        </div>
        <div className="min-w-0">
          <div className="flex items-center justify-center gap-1.5">
            <span
              className="font-mono text-base leading-none"
              style={{ color: roleTierColor }}
              aria-hidden
            >
              {iconFor(agent.role_tier)}
            </span>
            <span className="truncate text-base font-semibold">{displayName}</span>
          </div>
          <div className="truncate text-xs uppercase tracking-wider text-[var(--text-muted)]">
            {roleShortLabel(agent.role)}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {agent.seats > 1 && (
            <span
              className="rounded px-1.5 text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]"
              style={{ background: "var(--bg-surface)" }}
              title={`${agent.seats} seats configured`}
            >
              × {agent.seats}
            </span>
          )}
          <span
            className="rounded px-1.5 text-[11px] uppercase tracking-wider"
            style={{
              color: roleTierColor,
              background: `color-mix(in srgb, ${roleTierColor} 14%, transparent)`,
            }}
          >
            {stateLabel}
          </span>
          <span className="text-[10px] normal-case tracking-normal text-[var(--text-muted)]">
            live signal · provisional
          </span>
        </div>
      </div>

      <div
        className="truncate text-xs text-[var(--text-muted)]"
        title={agent.last_event ?? undefined}
      >
        {agent.last_event_at
          ? `${eventPhrase(agent.last_event)} · ${ageLabel}`
          : "never fired · configured only"}
      </div>

      {agent.last_error ? (
        <div className="whitespace-pre-wrap break-words rounded border border-rose-500/50 bg-rose-500/10 px-2 py-1.5 text-xs text-rose-900">
          Failed: {agent.last_error}
        </div>
      ) : agent.live_run ? (
        <div
          className="truncate rounded border border-emerald-500/50 bg-emerald-500/15 px-2 py-1.5 text-xs text-emerald-900"
          title={agent.live_run.decision_summary ?? agent.live_run.crew}
        >
          <span className="inline-flex items-center gap-1.5">
            <span className="relative inline-flex h-1.5 w-1.5">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-500/70" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-emerald-500" />
            </span>
            <span className="font-medium">working on:</span>{" "}
            {agent.live_run.decision_summary ?? `${prettyRole(agent.live_run.crew)} run`}
          </span>
        </div>
      ) : (
        <div
          className="truncate rounded bg-[var(--bg-surface)] px-2 py-1.5 text-xs text-[var(--text-muted)]"
          title={agent.last_output ?? undefined}
        >
          {agent.last_output && agent.last_output !== agent.last_event
            ? `last: ${agent.last_output}`
            : agent.last_event
              ? `last: ${eventPhrase(agent.last_event)}`
              : "last: waiting for first assignment"}
        </div>
      )}

      <div className="mt-auto text-center text-xs font-medium text-[var(--accent)] opacity-0 transition group-hover:opacity-100 group-focus:opacity-100">
        Open activity profile
      </div>

      {/* Project color accent strip */}
      <span
        className="pointer-events-none absolute inset-y-2 left-0 w-0.5 rounded-full"
        style={{ background: projectColor, opacity: 0.8 }}
      />
    </button>
  );
}

function AgentInspector({
  agent,
  refMs,
  onClose,
}: {
  agent: AgentState;
  refMs: number | null;
  onClose: () => void;
}) {
  const [includeCold, setIncludeCold] = useState(false);
  const memory = useQuery({
    queryKey: ["agent-memory", agent.id, includeCold],
    queryFn: () => fetchMemory(agent.id, includeCold),
    initialData: { memory: [], learned: [] },
  });
  const learned = memory.data.learned ?? [];
  const work = memory.data.work;
  const liveNowMs = useCurrentTime(refMs === null);
  const roleTierColor = `var(--color-role-${agent.role_tier})`;
  const displayName = agent.display_name?.trim() || prettyRole(agent.role);
  const mood = moodForStatus(agent.status);
  const stateLabel = labelForStatus(agent.status);
  const statusDetail = agent.detail;
  const lastSeen = agent.last_event_at
    ? formatDistanceToNowStrict(new Date(agent.last_event_at), {
        addSuffix: true,
        ...(refMs ? { now: new Date(refMs) } : {}),
      })
    : "not yet recorded";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/30 px-4 py-6 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label={`${displayName} activity profile`}
      onClick={onClose}
    >
      <section
        className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-[var(--line)] bg-[var(--bg-elevated)] p-5 shadow-2xl"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-4">
            <Avatar
              seed={agentSeedFor(agent.role, agent.project)}
              size={72}
              ring={roleTierColor}
              mood={mood}
            />
            <div>
              <div className="text-lg font-semibold">{displayName}</div>
              <div className="text-sm text-[var(--text-muted)]">
                {roleShortLabel(agent.role)} {agent.project ? `@ ${agent.project}` : "@ Shared"}
              </div>
              <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                <span className="rounded-full bg-sky-100 px-2 py-1 font-medium text-sky-700">
                  {stateLabel}
                  {statusDetail ? ` · ${statusDetail}` : ""}
                </span>
                <span className="rounded-full bg-slate-100 px-2 py-1 text-slate-600">
                  last seen {lastSeen}
                </span>
                {agent.seats > 1 && (
                  <span className="rounded-full bg-slate-100 px-2 py-1 text-slate-600">
                    {agent.seats} seats
                  </span>
                )}
              </div>
            </div>
          </div>
          <button
            type="button"
            className="rounded-full border border-[var(--line)] px-3 py-1 text-sm text-[var(--text-muted)] transition hover:border-[var(--accent)] hover:text-[var(--text-primary)]"
            onClick={onClose}
          >
            Close
          </button>
        </header>

        <div className="mt-5 grid gap-3 sm:grid-cols-3">
          <InspectorStat label="Current lane" value={agent.in_flight ? "Active run" : "Ready"} />
          <InspectorStat label="Today cost" value={`$${agent.cost_today_usd.toFixed(3)}`} />
          <InspectorStat label="Model tier" value={agent.tier === "unknown" ? "roster" : agent.tier} />
        </div>

        {agent.live_run && (
          <div className="mt-5 rounded-xl border border-emerald-500/50 bg-emerald-500/10 p-4">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-emerald-800">
              <span className="relative inline-flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-500/60" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
              </span>
              Currently working · started {liveElapsed(agent.live_run.started_at, refMs ?? liveNowMs)} ago
            </div>
            <p className="mt-2 text-sm leading-6 text-emerald-900">
              In a <span className="font-medium">{prettyRole(agent.live_run.crew)}</span>{" "}
              working session
              {agent.live_run.project ? ` for ${agent.live_run.project}` : ""}
              {agent.live_run.decision_summary ? (
                <>
                  {" "}on{" "}
                  <span className="font-medium">
                    &ldquo;{agent.live_run.decision_summary}&rdquo;
                  </span>
                </>
              ) : null}
              .
            </p>
            {agent.live_run.decision_id && (
              <div className="mt-2 text-xs text-emerald-800/80">
                Decision{" "}
                <span className="font-mono">{agent.live_run.decision_id.slice(0, 8)}</span>{" "}
                · run <span className="font-mono">{agent.live_run.run_id.slice(0, 8)}</span>
              </div>
            )}
          </div>
        )}

        {agent.last_error && (
          <div className="mt-5 whitespace-pre-wrap break-words rounded-xl border border-rose-500/50 bg-rose-500/10 p-4 text-sm text-rose-900">
            <div className="mb-1 text-xs font-semibold uppercase tracking-wider">Run failed</div>
            {agent.last_error}
          </div>
        )}

        <div className="mt-5 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
          <div className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Last output
          </div>
          <p className="mt-2 text-sm leading-6">
            {agent.last_output ??
              "No assignment has been recorded for this agent yet. They are configured in the crew and will light up when the next cron or approved decision reaches them."}
          </p>
        </div>

        <div className="mt-5 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
          <div className="flex items-center justify-between gap-3">
            <div className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
              Memory
            </div>
            <button
              type="button"
              onClick={() => setIncludeCold((value) => !value)}
              className="rounded border border-[var(--line)] px-2 py-1 text-xs text-[var(--text-muted)] hover:border-[var(--accent)] hover:text-[var(--text-primary)]"
            >
              {includeCold ? "Hot only" : "Load older sprints"}
            </button>
          </div>
          {learned.length > 0 && (
            <ul className="mt-3 space-y-2" aria-label="What this agent learned">
              {learned.map((item, i) => (
                <li key={`learned-${i}`} className="rounded-lg border-l-2 border-[var(--accent)] bg-white/70 px-3 py-2">
                  <div className="text-sm leading-5">{item.fact.length > 220 ? `${item.fact.slice(0, 219)}…` : item.fact}</div>
                  <div className="mt-1 flex flex-wrap gap-2 text-[11px] text-[var(--text-muted)]">
                    <span>learned</span>
                    <span>{item.kind}</span>
                    <span>{item.confidence} confidence</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {memory.data.memory.length > 0 ? (
            <ol className="mt-3 space-y-2">
              {memory.data.memory.slice(0, 6).map((record) => (
                <li key={record.id} className="rounded-lg bg-white/70 px-3 py-2">
                  <div className="text-sm leading-5">{record.summary}</div>
                  {record.details && (
                    <div className="mt-0.5 text-xs leading-5 text-[var(--text-muted)]">
                      {record.details.length > 160 ? `${record.details.slice(0, 159)}…` : record.details}
                    </div>
                  )}
                  <div className="mt-1 flex flex-wrap gap-2 text-[11px] text-[var(--text-muted)]">
                    <span>{record.tier}</span>
                    <span>{record.event}</span>
                    {record.sprint_number !== null && <span>Sprint {record.sprint_number}</span>}
                    {record.pr_url && (
                      <a className="text-[var(--accent)] hover:underline" href={record.pr_url} target="_blank" rel="noreferrer">
                        PR
                      </a>
                    )}
                  </div>
                </li>
              ))}
            </ol>
          ) : learned.length > 0 ? null : (
            <div className="mt-3 rounded-lg border border-dashed border-[var(--line)] bg-white/60 px-3 py-4 text-sm text-[var(--text-muted)]">
              No durable memory recorded for this agent yet.
            </div>
          )}
        </div>

        <div className="mt-5">
          <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Work
          </div>
          {work ? (
            <WorkList work={work} />
          ) : (
            <div className="text-sm text-[var(--text-muted)]">
              {work === null || memory.isError
                ? "Couldn't load this crew member's work."
                : "Loading…"}
            </div>
          )}
        </div>

        <div className="mt-5">
          <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Recent activity
          </div>
          {agent.recent_events.length > 0 ? (
            <ol className="space-y-2">
              {agent.recent_events.map((event) => (
                <li
                  key={`${event.ts}-${event.event}-${event.decision_id ?? ""}`}
                  className="flex gap-3 rounded-lg border border-[var(--line)] bg-white/70 px-3 py-2"
                >
                  <span
                    className="mt-1 size-2 shrink-0 rounded-full"
                    style={{ backgroundColor: roleTierColor }}
                    aria-hidden
                  />
                  <div className="min-w-0">
                    <div className="text-sm">{event.sentence}</div>
                    {event.detail && (
                      <div className="mt-0.5 text-xs leading-5 text-[var(--text-secondary,var(--text-muted))]">
                        {event.detail}
                      </div>
                    )}
                    <div className="mt-0.5 flex flex-wrap gap-2 text-[11px] text-[var(--text-muted)]">
                      <span>{formatDistanceToNowStrict(new Date(event.ts), { addSuffix: true })}</span>
                      {event.pr_url && (
                        <a
                          className="font-medium text-[var(--accent)] hover:underline"
                          href={event.pr_url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          PR
                        </a>
                      )}
                      {/* #335: the decision by what it is, not a bare id;
                          the id stays in the tooltip for cross-checking. */}
                      {event.decision_label && (
                        <span title={`Decision ${event.decision_id ?? ""}`}>
                          re: {event.decision_label}
                        </span>
                      )}
                    </div>
                  </div>
                </li>
              ))}
            </ol>
          ) : (
            <div className="rounded-lg border border-dashed border-[var(--line)] bg-white/60 px-3 py-4 text-sm text-[var(--text-muted)]">
              No recent run history for this crew member yet. They stay available until the next scheduled crew touch or assignment.
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

function InspectorStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] px-3 py-3">
      <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
        {label}
      </div>
      <div className="mt-1 text-sm font-medium">{value}</div>
    </div>
  );
}

function liveElapsed(startedAtIso: string, now: number): string {
  const elapsedSec = Math.max(0, Math.round((now - new Date(startedAtIso).getTime()) / 1000));
  if (elapsedSec < 60) return `${elapsedSec}s`;
  const min = Math.floor(elapsedSec / 60);
  const sec = elapsedSec % 60;
  if (min < 60) return sec ? `${min}m ${sec}s` : `${min}m`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin ? `${hr}h ${remMin}m` : `${hr}h`;
}

function useCurrentTime(enabled: boolean): number {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!enabled) return;
    const id = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(id);
  }, [enabled]);

  return now;
}
