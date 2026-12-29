"use client";

import { AuditChip, SprintAuditsProvider } from "@/components/sprint/AuditChip";
import WORDS_FOR_GOALS from "@/lib/generated/project-settings-wording.json";
import type { SprintAuditView } from "@/lib/sprint-audit";
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Avatar } from "@/components/Avatar";
import { ExpandableText } from "@/components/ExpandableText";
import { AgentChatPanel } from "@/components/agent-chat/AgentChatPanel";
import { SprintCrewList } from "@/components/sprint/SprintCrewList";
import { SprintPipeline } from "@/components/sprint/SprintPipeline";
import { TaskDrawer } from "@/components/sprint/TaskDrawer";
import { WarRoomChip } from "@/components/war-room/WarRoomChip";
import { milestoneChip, roadmapLine } from "@/lib/plan-milestones";
import { LaunchBriefNotice } from "@/components/home/LaunchBriefNotice";
import { launchHeaderFor } from "@/lib/launch-state";
import { warRoomPriorityOf } from "@/lib/war-room";
import {
  type AgentState,
  type SprintBoard as Board,
  type SprintCard,
  type SprintColumn,
  type SprintReviewer,
  type SprintWindow,
  type Task,
  type PlanItem,
} from "@/lib/schemas";
import { prettyRole } from "@/lib/roles";
import { breakdownLine, cardPlan, openPrBreakdown } from "@/lib/card-plan";
import { colorFor, registerProjects } from "@/lib/project-color";
import { pickupNotice } from "@/lib/pickup-notice";
import { withApproved } from "@/lib/sprint-approval";
import {
  buildSprintCrew,
  uniqueTasks,
  memberAsAgent,
  sprintContextNote,
  type SprintCrewMember,
} from "@/lib/sprint-crew";
import { decisionStatusLine, stripApprovalSection } from "@/lib/sprint-status";
import { blockedTaskCode, blockedTaskReason } from "@/lib/task-blocked";
import { proposalBodyFor } from "@/lib/proposal-body";
import { latestSprintGoal, proposalIdentity } from "@/lib/sprint-identity";

async function fetchAgents(): Promise<AgentState[]> {
  const r = await fetch("/api/agents", { cache: "no-store" });
  if (!r.ok) throw new Error("agents fetch failed");
  const body = await r.json();
  return body.agents as AgentState[];
}

// Backlog is intentionally absent from the rendered order — the column
// still exists in the schema for compatibility, but it's unused in
// today's flow and hiding it removes a permanently empty lane from the
// operator's view.
const COLUMN_ORDER: SprintColumn[] = [
  "awaiting_you",
  "approved",
  "in_progress",
  "review",
  "done",
];

const COLUMN_LABEL: Record<SprintColumn, string> = {
  backlog: "Backlog",
  awaiting_you: "Awaiting You",
  approved: "Approved",
  in_progress: "In Progress",
  review: "Review",
  done: "Done",
};

const COLUMN_HINT: Record<SprintColumn, string> = {
  backlog: "Ideas drafted, not yet up for approval.",
  awaiting_you: "Pending your decision.",
  approved: "Approved · engineer crew queued.",
  in_progress: "Engineer crew at work or CI running.",
  review: "PR open · CI green · waiting on merge.",
  done: "Shipped.",
};

// Swimlane lanes — the work columns subtasks are distributed across. Mirrors
// the server-side taskBoardColumn() mapping in lib/queries.ts.
const SWIMLANE_LANES: Array<{ key: SprintColumn; label: string }> = [
  { key: "approved", label: "Queued" },
  { key: "in_progress", label: "In Progress" },
  { key: "review", label: "Review" },
  { key: "done", label: "Done" },
];

function taskLane(status: Task["status"]): SprintColumn | null {
  switch (status) {
    case "unassigned":
    case "queued":
      return "approved";
    case "in_progress":
    case "blocked":
      return "in_progress";
    case "review":
      return "review";
    case "done":
      return "done";
    default:
      return null; // cancelled — not shown
  }
}

// A single rendered tile in the board (kanban) view: either one subtask (the
// common case, shown as a child of its Story) or a whole Story (when it has no
// subtasks yet or still needs a Story-level action).
type BoardItem =
  | { kind: "subtask"; task: Task; parent: SprintCard }
  | { kind: "story"; card: SprintCard };

const WINDOW_OPTIONS: Array<{ value: SprintWindow; label: string }> = [
  { value: "this_week", label: "This week" },
  { value: "last_week", label: "Last week" },
  { value: "last_30d", label: "30d" },
  { value: "last_90d", label: "90d" },
  { value: "all", label: "All" },
];

async function fetchBoard(project: string | null, window: SprintWindow): Promise<Board> {
  const params = new URLSearchParams({ window });
  if (project) params.set("project", project);
  const url = `/api/sprint-board?${params.toString()}`;
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error("sprint board fetch failed");
  return r.json();
}

// Per-story collapse overrides for the swimlane, backed by sessionStorage so
// they survive the 5s refetch but reset with the tab. Exposed as an external
// store for useSyncExternalStore (SSR-safe, no setState-in-effect).
const collapseListeners = new Set<() => void>();

function subscribeCollapse(cb: () => void): () => void {
  collapseListeners.add(cb);
  return () => collapseListeners.delete(cb);
}

function getCollapseOverride(decisionId: string): boolean | null {
  if (typeof window === "undefined") return null;
  const v = window.sessionStorage.getItem(`sprint-collapse:${decisionId}`);
  return v === null ? null : v === "1";
}

function setCollapseOverride(decisionId: string, collapsed: boolean): void {
  window.sessionStorage.setItem(`sprint-collapse:${decisionId}`, collapsed ? "1" : "0");
  collapseListeners.forEach((cb) => cb());
}

function primaryOwner(card: SprintCard): string | null {
  // Most common task owner on this card — what the operator scans for.
  const counts = new Map<string, number>();
  for (const t of card.tasks) {
    const name = t.owner_display_name;
    if (!name) continue;
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  let best: string | null = null;
  let bestCount = 0;
  for (const [name, n] of counts) {
    if (n > bestCount) {
      best = name;
      bestCount = n;
    }
  }
  return best;
}

const CLOSED_REVIEW_STATES = new Set(["closed", "superseded", "rejected", "timed_out"]);
export const SHOW_UNSHIPPED_HINT =
  "Sprints that shipped nothing: PR closed without merging, superseded, or a proposal you rejected or that expired. Each card says which.";

const WINDOW_VALUES = new Set<SprintWindow>(WINDOW_OPTIONS.map((o) => o.value));

export function SprintBoard({
  initial,
  initialProject = null,
  initialWindow = "last_30d",
  initialAgents = [],
  initialAudits = {},
  launchBriefProjects = [],
}: {
  initial: Board;
  initialProject?: string | null;
  initialWindow?: SprintWindow;
  initialAgents?: AgentState[];
  // sprint-audit: the latest verdict per sprint decision (read server-side).
  initialAudits?: Record<string, SprintAuditView>;
  launchBriefProjects?: string[];
}) {
  // The URL is the single source of truth for navigation state — so views are
  // shareable, survive the 5s refetch/refresh, and the browser Back button
  // closes the task drawer instead of leaving the page.
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const setParams = useCallback(
    (mut: (p: URLSearchParams) => void, opts?: { push?: boolean }) => {
      const p = new URLSearchParams(searchParams.toString());
      mut(p);
      const qs = p.toString();
      const url = qs ? `${pathname}?${qs}` : pathname;
      if (opts?.push) router.push(url, { scroll: false });
      else router.replace(url, { scroll: false });
    },
    [router, pathname, searchParams],
  );

  const tab = searchParams.get("project"); // null = All
  const windowParam = searchParams.get("window") as SprintWindow | null;
  const window: SprintWindow =
    windowParam && WINDOW_VALUES.has(windowParam) ? windowParam : "last_30d";
  const view: "swimlane" | "board" | "pipeline" =
    searchParams.get("view") === "board"
      ? "board"
      : searchParams.get("view") === "pipeline"
        ? "pipeline"
        : "swimlane";
  const ownerFilter = searchParams.get("agent");
  const sprintParam = searchParams.get("sprint");
  const sprintFilter = sprintParam && /^\d+$/.test(sprintParam) ? Number(sprintParam) : null;
  const showClosed = searchParams.get("closed") === "1";
  const taskId = searchParams.get("task");

  const setTab = (p: string | null) =>
    setParams((sp) => (p ? sp.set("project", p) : sp.delete("project")));
  const setWindow = (w: SprintWindow) =>
    setParams((sp) => (w === "last_30d" ? sp.delete("window") : sp.set("window", w)));
  const setView = (v: "swimlane" | "board" | "pipeline") =>
    setParams((sp) => (v === "swimlane" ? sp.delete("view") : sp.set("view", v)));
  const setOwnerFilter = (v: string | null) =>
    setParams((sp) => (v ? sp.set("agent", v) : sp.delete("agent")));
  const setSprintFilter = (v: number | null) =>
    setParams((sp) => (v !== null ? sp.set("sprint", String(v)) : sp.delete("sprint")));
  const setShowClosed = (v: boolean) =>
    setParams((sp) => (v ? sp.set("closed", "1") : sp.delete("closed")));
  // Opening a task pushes a history entry so browser Back closes the drawer;
  // the Close button strips the param in place.
  const openTask = (t: Task) => setParams((sp) => sp.set("task", t.id), { push: true });
  const closeTask = () => setParams((sp) => sp.delete("task"));
  const clearFilters = () =>
    setParams((sp) => {
      sp.delete("project");
      sp.delete("agent");
      sp.delete("sprint");
      sp.delete("closed");
    });

  const { data } = useQuery({
    queryKey: ["sprint-board", tab, window],
    queryFn: () => fetchBoard(tab, window),
    initialData: tab === initialProject && window === initialWindow ? initial : undefined,
    refetchInterval: 15_000,
  });

  const board = data ?? initial;

  // The roster the header strip's crew list reads (#294) — same query key
  // as the Roster page, so the two views share one cache entry.
  const { data: agentsData } = useQuery({
    queryKey: ["roster"],
    queryFn: fetchAgents,
    initialData: initialAgents,
    refetchInterval: 15_000,
  });
  const agents = agentsData ?? initialAgents;

  // Talk-in-place (#294): the chat panel is the Roster's own, opened with a
  // sprint context note so the agent's first answer knows its cards.
  const [chatTarget, setChatTarget] = useState<{
    agent: AgentState;
    context: string;
  } | null>(null);
  const handleTalk = useCallback(
    (args: {
      project: string;
      sprint_number: number | null;
      goal: string | null;
      member: SprintCrewMember;
    }) => {
      setChatTarget({
        agent: memberAsAgent(args.member, args.project),
        context: sprintContextNote(args),
      });
    },
    [],
  );

  // Deep-link / URL-driven drawer: resolve ?task=<id> against the loaded board.
  const selectedTask = useMemo<Task | null>(() => {
    if (!taskId) return null;
    for (const c of board.cards) {
      const t = c.tasks.find((task) => task.id === taskId);
      if (t) return t;
    }
    return null;
  }, [taskId, board.cards]);

  // Stable palette assignments.
  registerProjects(board.projects);

  const ownerOptions = useMemo(() => {
    const set = new Set<string>();
    for (const c of board.cards) {
      for (const t of c.tasks) {
        if (t.owner_display_name) set.add(t.owner_display_name);
      }
    }
    return [...set].sort((a, b) => a.localeCompare(b));
  }, [board.cards]);

  const sprintOptions = useMemo(() => {
    const set = new Set<number>();
    for (const c of board.cards) {
      if (c.sprint_number !== null) set.add(c.sprint_number);
    }
    return [...set].sort((a, b) => b - a);
  }, [board.cards]);

  const filteredCards = useMemo(() => {
    return board.cards.filter((c) => {
      if (!showClosed && CLOSED_REVIEW_STATES.has(c.review_status)) return false;
      if (sprintFilter !== null && c.sprint_number !== sprintFilter) return false;
      if (ownerFilter !== null) {
        const matches = c.tasks.some((t) => t.owner_display_name === ownerFilter);
        if (!matches) return false;
      }
      return true;
    });
  }, [board.cards, showClosed, sprintFilter, ownerFilter]);

  // Board view: each subtask is its own card, placed in the column matching its
  // own status (not the Story's overall stage), with a parent-Story chip. A slim
  // Story card is kept only when the Story has no subtasks yet, or still needs a
  // decision-level action (approve / auto-merge) that lives at the Story level.
  const boardItemsByColumn = useMemo(() => {
    const m = new Map<SprintColumn, BoardItem[]>();
    const push = (col: SprintColumn, item: BoardItem) => {
      const arr = m.get(col) ?? [];
      arr.push(item);
      m.set(col, arr);
    };
    for (const c of filteredCards) {
      const laneTasks = c.tasks.filter((t) => {
        if (taskLane(t.status) === null) return false;
        if (ownerFilter !== null && t.owner_display_name !== ownerFilter) return false;
        return true;
      });
      const needsStoryCard = c.column === "awaiting_you" || c.can_auto_merge;
      if (laneTasks.length > 0) {
        for (const t of laneTasks) {
          push(taskLane(t.status)!, { kind: "subtask", task: t, parent: c });
        }
        if (needsStoryCard) push(c.column, { kind: "story", card: c });
      } else {
        push(c.column, { kind: "story", card: c });
      }
    }
    return m;
  }, [filteredCards, ownerFilter]);

  return (
    <SprintAuditsProvider audits={initialAudits}>
    <ViewerIsFounder.Provider value={board.viewer_is_founder}>
      <div className="flex flex-col gap-4">
        <LaunchBriefNotice projects={tab ? launchBriefProjects.filter((project) => project === tab) : launchBriefProjects} />
        {/* Condensed control bar: project tabs on the left; window, filters and
            the view toggle share one wrapping row on the right so the board sits
            higher up the page. */}
        <div className="flex flex-col gap-2 xl:flex-row xl:items-center xl:justify-between">
          <Tabs current={tab} projects={board.projects} onChange={setTab} />
          <div className="flex flex-wrap items-center gap-2">
            <FilterRow
              ownerOptions={ownerOptions}
              owner={ownerFilter}
              onOwnerChange={setOwnerFilter}
              sprintOptions={sprintOptions}
              sprint={sprintFilter}
              onSprintChange={setSprintFilter}
              showClosed={showClosed}
              onShowClosedChange={setShowClosed}
            />
            <WindowFilter current={window} onChange={setWindow} />
            <ViewToggle view={view} onChange={setView} />
          </div>
        </div>
        <SprintHeaderStrip
          cards={filteredCards}
          activeProject={tab}
          onSelectProject={setTab}
          agents={agents}
          onTalk={handleTalk}
        />
        {filteredCards.length === 0 ? (
          <EmptyBoard
            window={window}
            tab={tab}
            ownerFilter={ownerFilter}
            sprintFilter={sprintFilter}
            onClear={clearFilters}
            onWiden={() => setWindow("last_30d")}
          />
        ) : view === "pipeline" ? (
          <SprintPipeline cards={filteredCards} />
        ) : view === "swimlane" ? (
          <SwimlaneBoard cards={filteredCards} onTaskSelect={openTask} />
        ) : (
          <>
          {breakdownLine(openPrBreakdown(filteredCards)) && (
            <p data-open-pr-breakdown className="text-xs text-[var(--text-muted)]">
              {breakdownLine(openPrBreakdown(filteredCards))} Counted from the cards shown here, so a project tab or filter changes it.
            </p>
          )}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3 xl:grid-cols-5">
            {COLUMN_ORDER.map((col) => (
              <Column
                key={col}
                column={col}
                items={boardItemsByColumn.get(col) ?? []}
                onTaskSelect={openTask}
              />
            ))}
          </div>
          </>
        )}
        <JargonLegend />
        {selectedTask && (
          <TaskDrawer
            task={selectedTask}
            discussion={
              board.cards.find((card) => card.decision_id === selectedTask.decision_id)
                ?.structured_plan?.discussion ?? []
            }
            onClose={closeTask}
          />
        )}
        {chatTarget && (
          <AgentChatPanel
            agent={chatTarget.agent}
            sprintContext={chatTarget.context}
            onClose={() => setChatTarget(null)}
          />
        )}
      </div>
    </ViewerIsFounder.Provider>
    </SprintAuditsProvider>
  );
}

function FilterRow({
  ownerOptions,
  owner,
  onOwnerChange,
  sprintOptions,
  sprint,
  onSprintChange,
  showClosed,
  onShowClosedChange,
}: {
  ownerOptions: string[];
  owner: string | null;
  onOwnerChange: (v: string | null) => void;
  sprintOptions: number[];
  sprint: number | null;
  onSprintChange: (v: number | null) => void;
  showClosed: boolean;
  onShowClosedChange: (v: boolean) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <label className="flex items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5">
        <span className="text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
          Agent
        </span>
        <select
          value={owner ?? ""}
          onChange={(e) => onOwnerChange(e.target.value || null)}
          className="bg-transparent text-xs text-[var(--text-primary)] outline-none"
        >
          <option value="">All</option>
          {ownerOptions.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <label className="flex items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5">
        <span className="text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
          Sprint
        </span>
        <select
          value={sprint ?? ""}
          onChange={(e) => onSprintChange(e.target.value ? Number(e.target.value) : null)}
          className="bg-transparent text-xs text-[var(--text-primary)] outline-none"
        >
          <option value="">All</option>
          {sprintOptions.map((n) => (
            <option key={n} value={n}>
              Sprint {n}
            </option>
          ))}
        </select>
      </label>
      {/* The old "closed or rejected" label read as if every hidden sprint was
          rejected; most are approved sprints whose PR closed. Each card names
          its own state. */}
      <label
        title={SHOW_UNSHIPPED_HINT}
        className="flex items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5 text-[var(--text-muted)]"
      >
        <input
          type="checkbox"
          checked={showClosed}
          onChange={(e) => onShowClosedChange(e.target.checked)}
        />
        <span>Show unshipped</span>
      </label>
    </div>
  );
}

function WindowFilter({
  current,
  onChange,
}: {
  current: SprintWindow;
  onChange: (w: SprintWindow) => void;
}) {
  return (
    <div className="flex shrink-0 items-center gap-1 overflow-x-auto rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-1.5">
      {WINDOW_OPTIONS.map((option) => (
        <button
          key={option.value}
          type="button"
          onClick={() => onChange(option.value)}
          className={`rounded-lg px-3 py-1.5 text-xs transition-colors ${
            current === option.value
              ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
              : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          }`}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function Tabs({
  current,
  projects,
  onChange,
}: {
  current: string | null;
  projects: string[];
  onChange: (p: string | null) => void;
}) {
  return (
    <div className="flex items-center gap-1 overflow-x-auto rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-1.5">
      <TabButton label="All" active={current === null} color="var(--text-muted)" onClick={() => onChange(null)} />
      {projects.map((p) => (
        <TabButton
          key={p}
          label={p}
          active={current === p}
          color={colorFor(p)}
          onClick={() => onChange(p)}
        />
      ))}
    </div>
  );
}

function TabButton({
  label,
  active,
  color,
  onClick,
}: {
  label: string;
  active: boolean;
  color: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`relative flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs transition-colors ${
        active
          ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
      }`}
    >
      <span className="inline-block size-1.5 rounded-full" style={{ background: color }} />
      {label}
    </button>
  );
}

function SprintHeaderStrip({
  cards,
  activeProject,
  onSelectProject,
  agents,
  onTalk,
}: {
  cards: SprintCard[];
  activeProject: string | null;
  onSelectProject: (project: string | null) => void;
  agents: AgentState[];
  onTalk: (args: {
    project: string;
    sprint_number: number | null;
    goal: string | null;
    member: SprintCrewMember;
  }) => void;
}) {
  const byProject = useMemo(() => {
    const map = new Map<string, SprintCard[]>();
    for (const card of cards) {
      const arr = map.get(card.project) ?? [];
      arr.push(card);
      map.set(card.project, arr);
    }
    return [...map.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [cards]);
  if (byProject.length === 0) return null;
  return (
    <div className="grid grid-cols-1 gap-2 xl:grid-cols-3">
      {byProject.map(([project, projectCards]) => {
        const sprint = projectCards
          .map((card) => card.sprint_number)
          .filter((value): value is number => value !== null)
          .sort((a, b) => b - a)[0];
        // Each task once, however many of this decision's cards carry it (#764).
        const tasks = uniqueTasks(projectCards);
        const unassigned = tasks.filter((task) => task.status === "unassigned").length;
        const queued = tasks.filter((task) => task.status === "queued").length;
        const review = tasks.filter((task) => task.status === "review").length;
        const blocked = tasks.filter((task) => task.status === "blocked").length;
        // Take the goal from the sprint this header names, not from whichever
        // card happens to come first. Mixing them showed one sprint's number
        // over another sprint's goal (#199).
        const goal = latestSprintGoal(projectCards, sprint);
        // #533: no numbered sprint yet means the project is still launching;
        // the header tells that story instead of a placeholder "Sprint ?".
        const launch = sprint === undefined ? launchHeaderFor(projectCards) : null;
        const isActive = activeProject === project;
        return (
          <div
            key={project}
            className={`rounded-xl border bg-[var(--bg-surface)] p-3 ${
              isActive ? "border-[var(--accent)]/50" : "border-[var(--line)]"
            }`}
          >
            {/* Clicking the header focuses this project (toggles back to All). */}
            <button
              type="button"
              onClick={() => onSelectProject(isActive ? null : project)}
              className="flex w-full items-center gap-2 text-left"
              title={isActive ? "Show all projects" : `Focus ${project}`}
            >
              <span className="size-2 rounded-full" style={{ backgroundColor: colorFor(project) }} />
              <span className="font-semibold text-[var(--text-primary)] hover:text-[var(--accent)]">
                {project}
              </span>
              <span className="ml-auto text-xs text-[var(--text-muted)]">
                {sprint !== undefined ? `Sprint ${sprint}` : (launch?.label ?? "Setting up")}
              </span>
            </button>
            <div className="mt-1 line-clamp-2 text-xs text-[var(--text-muted)]">
              {goal ?? launch?.line ?? "No structured sprint goal recorded yet."}
            </div>
            <div className="mt-2 flex flex-wrap gap-1.5 text-[10px]">
              <Pill label={`${tasks.length} tasks`} tone="muted" />
              {unassigned > 0 && (
                <Pill label={`${unassigned} in backlog`} tone="warn" />
              )}
              <Pill label={`${queued} queued`} tone="muted" />
              <Pill label={`${review} review`} tone="success" />
              {blocked > 0 && <Pill label={`${blocked} blocked`} tone="danger" />}
            </div>
            <SprintCrewList
              crew={buildSprintCrew(
                sprint !== undefined
                  ? projectCards.filter((card) => card.sprint_number === sprint)
                  : projectCards,
                agents,
              )}
              onTalk={(member) =>
                onTalk({ project, sprint_number: sprint ?? null, goal: goal ?? null, member })
              }
            />
          </div>
        );
      })}
    </div>
  );
}

// Shown when the current filter/window combination hides every story — names
// the active filters and offers one-click ways out instead of a dead end.
function EmptyBoard({
  window,
  tab,
  ownerFilter,
  sprintFilter,
  onClear,
  onWiden,
}: {
  window: SprintWindow;
  tab: string | null;
  ownerFilter: string | null;
  sprintFilter: number | null;
  onClear: () => void;
  onWiden: () => void;
}) {
  const active: string[] = [];
  if (tab) active.push(`project: ${tab}`);
  if (ownerFilter) active.push(`agent: ${ownerFilter}`);
  if (sprintFilter !== null) active.push(`sprint ${sprintFilter}`);
  const hasFilters = active.length > 0;
  const windowLabel = WINDOW_OPTIONS.find((o) => o.value === window)?.label ?? window;
  const canWiden = window === "this_week" || window === "last_week";
  return (
    <div className="rounded-lg border border-dashed border-[var(--line)] p-8 text-center">
      <div className="text-sm text-[var(--text-muted)]">
        {hasFilters
          ? "No stories match the current filters."
          : `No stories in the “${windowLabel}” window.`}
      </div>
      {hasFilters && (
        <div className="mt-2 flex flex-wrap justify-center gap-1.5">
          {active.map((a) => (
            <span
              key={a}
              className="rounded bg-[var(--bg-surface)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]"
            >
              {a}
            </span>
          ))}
        </div>
      )}
      <div className="mt-3 flex flex-wrap justify-center gap-2 text-xs">
        {hasFilters && (
          <button
            type="button"
            onClick={onClear}
            className="rounded-md border border-[var(--line)] px-3 py-1 text-[var(--text-primary)] hover:border-[var(--accent)]/50"
          >
            Clear filters
          </button>
        )}
        {canWiden && (
          <button
            type="button"
            onClick={onWiden}
            className="rounded-md border border-[var(--line)] px-3 py-1 text-[var(--text-muted)] hover:border-[var(--accent)]/50 hover:text-[var(--text-primary)]"
          >
            Widen to 30 days
          </button>
        )}
      </div>
    </div>
  );
}

function ViewToggle({
  view,
  onChange,
}: {
  view: "swimlane" | "board" | "pipeline";
  onChange: (v: "swimlane" | "board" | "pipeline") => void;
}) {
  return (
    <div className="flex shrink-0 items-center gap-1 rounded-md border border-[var(--line)] p-0.5 text-[10px]">
      {(["swimlane", "board", "pipeline"] as const).map((v) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          className={`rounded px-2 py-1 uppercase tracking-wider transition ${
            view === v
              ? "bg-[var(--accent)]/15 text-[var(--accent)]"
              : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          }`}
        >
          {v}
        </button>
      ))}
    </div>
  );
}

// Swimlane: one row per story. Story card pinned in the left rail; its
// subtasks distributed across the work lanes by status, connected by a
// dotted lineage spine.
function SwimlaneBoard({
  cards,
  onTaskSelect,
}: {
  cards: SprintCard[];
  onTaskSelect: (task: Task) => void;
}) {
  if (cards.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-[var(--line)] p-8 text-center text-sm text-[var(--text-muted)]">
        No stories in this window.
      </div>
    );
  }
  // Most-recent (lowest age) first.
  const rows = [...cards].sort((a, b) => a.age_minutes - b.age_minutes);
  const gridCols = `minmax(240px, 1.1fr) repeat(${SWIMLANE_LANES.length}, minmax(0, 1fr))`;
  return (
    <div className="overflow-x-auto">
      <div className="min-w-[860px]">
        {/* Header */}
        <div className="grid gap-3 pb-2" style={{ gridTemplateColumns: gridCols }}>
          <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Story
          </div>
          {SWIMLANE_LANES.map((lane) => (
            <div
              key={lane.key}
              className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]"
            >
              {lane.label}
            </div>
          ))}
        </div>
        {/* Rows */}
        <div className="space-y-3">
          {rows.map((card) => (
            <SwimlaneRow
              key={card.decision_id}
              card={card}
              gridCols={gridCols}
              onTaskSelect={onTaskSelect}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function SwimlaneRow({
  card,
  gridCols,
  onTaskSelect,
}: {
  card: SprintCard;
  gridCols: string;
  onTaskSelect: (task: Task) => void;
}) {
  // Bucket this story's subtasks into lanes.
  const byLane = new Map<SprintColumn, Task[]>();
  for (const t of card.tasks) {
    const lane = taskLane(t.status);
    if (lane === null) continue;
    const arr = byLane.get(lane) ?? [];
    arr.push(t);
    byLane.set(lane, arr);
  }
  const hasSubtasks = card.tasks.some((t) => taskLane(t.status) !== null);

  // Fully-shipped stories collapse by default so active work isn't buried in
  // wide windows; the operator can override per-row (persisted for the tab
  // session via sessionStorage). useSyncExternalStore keeps SSR and the first
  // client paint agreeing on the auto default, then swaps in the stored value.
  const active = card.tasks.filter((t) => t.status !== "cancelled");
  const allDone = active.length > 0 && active.every((t) => t.status === "done");
  const override = useSyncExternalStore(
    subscribeCollapse,
    () => getCollapseOverride(card.decision_id),
    () => null,
  );
  const collapsed = override ?? allDone;
  const toggle = () => setCollapseOverride(card.decision_id, !collapsed);

  return (
    <div className="relative rounded-lg border border-[var(--line)] bg-[var(--bg-surface)]/40 p-2">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={!collapsed}
        title={collapsed ? "Expand story" : "Collapse story"}
        className="absolute right-1 top-1 z-10 rounded px-1 text-[10px] leading-none text-[var(--text-muted)] hover:text-[var(--text-primary)]"
      >
        {collapsed ? "▸" : "▾"}
      </button>
      {/* Dotted lineage spine across the lane area (expanded only). */}
      {!collapsed && (
        <div
          className="pointer-events-none absolute left-[240px] right-2 top-7 border-t border-dashed border-[var(--line)]"
          aria-hidden
        />
      )}
      <ul
        className="grid items-start gap-3"
        style={{ gridTemplateColumns: collapsed ? "minmax(240px, 1.1fr) 3fr" : gridCols }}
      >
        {/* Rail: the story card (inline task list suppressed). */}
        <Card card={card} onTaskSelect={onTaskSelect} hideInlineTasks />
        {collapsed ? (
          <CollapsedLaneSummary byLane={byLane} allDone={allDone} onExpand={toggle} />
        ) : (
          /* Lane cells. */
          SWIMLANE_LANES.map((lane) => {
            const tasks = byLane.get(lane.key) ?? [];
            return (
              <li key={lane.key} className="space-y-2">
                {tasks.map((t) => (
                  <SubtaskCard key={t.id} task={t} onSelect={onTaskSelect} />
                ))}
                {tasks.length === 0 && lane.key === "approved" && !hasSubtasks && (
                  <div className="rounded border border-dashed border-[var(--line)] px-2 py-3 text-center text-[9px] text-[var(--text-muted)]">
                    no subtasks yet
                  </div>
                )}
              </li>
            );
          })
        )}
      </ul>
    </div>
  );
}

// Collapsed swimlane row: one-line lane tallies instead of the full grid.
function CollapsedLaneSummary({
  byLane,
  allDone,
  onExpand,
}: {
  byLane: Map<SprintColumn, Task[]>;
  allDone: boolean;
  onExpand: () => void;
}) {
  return (
    <li className="flex items-center gap-2 self-center">
      {allDone && (
        <span className="rounded bg-[var(--state-success)]/15 px-1.5 py-0.5 text-[9px] uppercase tracking-wider text-[var(--state-success)]">
          shipped
        </span>
      )}
      <button
        type="button"
        onClick={onExpand}
        className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
      >
        {SWIMLANE_LANES.map((lane) => {
          const n = (byLane.get(lane.key) ?? []).length;
          return (
            <span
              key={lane.key}
              className={n === 0 ? "opacity-40" : undefined}
            >
              {lane.label} {n}
            </span>
          );
        })}
        <span className="text-[var(--accent)]">· expand</span>
      </button>
    </li>
  );
}

function SubtaskCard({
  task,
  onSelect,
  parent,
}: {
  task: Task;
  onSelect: (task: Task) => void;
  // When set (board view), a slim parent-Story chip is shown above the card so
  // each subtask reads as a child of its Story. Omitted in the swimlane, where
  // the parent is already the row's left rail.
  parent?: SprintCard;
}) {
  const isUnassigned = task.status === "unassigned";
  const isBlocked = task.status === "blocked";
  const blockedReason = blockedTaskReason(task);
  const blockedCode = blockedTaskCode(task);
  const owner = task.owner_display_name;
  return (
    <div className={parent ? "border-l-2 border-[var(--line)] pl-2" : undefined}>
      {parent && <ParentChip card={parent} />}
      <button
        type="button"
        onClick={() => onSelect(task)}
        className={`block w-full rounded-md border p-2 text-left transition hover:border-[var(--accent)]/50 ${
          isBlocked
            ? "border-[var(--state-danger)]/50 bg-[var(--state-danger)]/5"
            : isUnassigned
              ? "border-dashed border-amber-300/70 bg-amber-50/40"
              : "border-[var(--line)] bg-[var(--bg-elevated)]"
        }`}
        title={task.description || task.title}
      >
        <div className="line-clamp-2 text-[11px] font-medium leading-snug text-[var(--text-primary)]">
          {task.title}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-1 text-[9px] text-[var(--text-muted)]">
          <WarRoomChip priority={warRoomPriorityOf(task.payload)} />
          <span className="rounded bg-[var(--bg-surface)] px-1 font-mono uppercase">
            {task.estimated_effort}
          </span>
          {isBlocked && (
            <span className="rounded bg-[var(--state-danger)]/15 px-1 uppercase text-[var(--state-danger)]">
              blocked
            </span>
          )}
          <span className="truncate">
            {owner ? `👤 ${owner}` : isUnassigned ? "⏳ auto-assigned" : "—"}
          </span>
        </div>
        {isBlocked && (
          <div
            className="mt-1 line-clamp-2 text-[10px] leading-snug text-[var(--state-danger)]"
            title={blockedReason ?? undefined}
          >
            {blockedReason ??
              "Blocked — no reason was recorded for this task."}
            {blockedCode && <span className="font-mono"> ({blockedCode})</span>}
          </div>
        )}
      </button>
    </div>
  );
}

const GOAL_WORDS = WORDS_FOR_GOALS.goal_source;

// ten-sprint-plan D6: where the sprint's goal came from, and its milestone.
function GoalSourceChip({ plan }: { plan: SprintCard["structured_plan"] }) {
  if (!plan || (!plan.goal_source && !plan.milestone)) return null;
  const tone =
    plan.goal_source === "unconfirmed"
      ? "border-[var(--state-warning,#d97706)]/50 text-[var(--text-muted)]"
      : "border-[var(--accent)]/40 text-[var(--text-primary)]";
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1 text-[10px]" data-goal-source={plan.goal_source ?? "crew"}>
      {plan.goal_source && (
        <span className={`rounded border px-1.5 py-0.5 ${tone}`}>{GOAL_WORDS[plan.goal_source]}</span>
      )}
      {plan.milestone && <span className="text-[var(--text-muted)]">Milestone: {plan.milestone}</span>}
    </div>
  );
}

// Slim lineage header above a subtask card in the board view: the project dot +
// the parent Story's goal/summary, so the subtask reads as that Story's child.
function ParentChip({ card }: { card: SprintCard }) {
  const color = colorFor(card.project);
  const label = card.structured_plan?.goal || card.summary;
  return (
    <div
      className="mb-1 flex items-center gap-1 truncate text-[9px] uppercase tracking-wider text-[var(--text-muted)]"
      title={card.summary}
    >
      <span
        className="h-1.5 w-1.5 shrink-0 rounded-full"
        style={{ background: color }}
        aria-hidden
      />
      <span className="truncate">{truncate(label, 42)}</span>
    </div>
  );
}

function Column({
  column,
  items,
  onTaskSelect,
}: {
  column: SprintColumn;
  items: BoardItem[];
  onTaskSelect: (task: Task) => void;
}) {
  const stalled = items.filter(
    (it) =>
      (it.kind === "story" && it.card.stalled) ||
      (it.kind === "subtask" && it.task.status === "blocked"),
  ).length;
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-3">
      {/* Sticky so the column label stays visible while scrolling a long lane
          (the document is the vertical scroller on this page). */}
      <header className="sticky top-0 z-10 -mx-3 -mt-3 mb-2 flex items-center gap-2 rounded-t-xl border-b border-[var(--line)] bg-[var(--bg-surface)]/95 px-3 py-2 backdrop-blur">
        <h3 className="text-xs font-medium uppercase tracking-wider text-[var(--text-primary)]">
          {COLUMN_LABEL[column]}
        </h3>
        <span className="text-[10px] text-[var(--text-muted)]">{items.length}</span>
        {stalled > 0 && (
          <span className="ml-auto rounded bg-[var(--state-warn)]/15 px-1 text-[9px] uppercase tracking-wider text-[var(--state-warn)]">
            {stalled} stalled
          </span>
        )}
      </header>
      <p className="mb-3 text-[10px] text-[var(--text-muted)]">{COLUMN_HINT[column]}</p>
      <ul className="flex flex-col gap-2">
        {items.length === 0 ? (
          <li className="rounded-md border border-dashed border-[var(--line)] p-3 text-center text-[10px] text-[var(--text-muted)]">
            empty
          </li>
        ) : (
          items.map((it) =>
            it.kind === "subtask" ? (
              <li key={`t-${it.task.id}`}>
                <SubtaskCard task={it.task} parent={it.parent} onSelect={onTaskSelect} />
              </li>
            ) : (
              // Story-level tile (no subtasks yet, or needs approve/merge): keep
              // the full card but suppress the inline subtask list — subtasks are
              // their own cards now.
              <Card
                key={`c-${it.card.decision_id}`}
                card={it.card}
                onTaskSelect={onTaskSelect}
                hideInlineTasks
              />
            ),
          )
        )}
      </ul>
    </div>
  );
}

function Card({
  card,
  onTaskSelect,
  hideInlineTasks = false,
}: {
  card: SprintCard;
  onTaskSelect: (task: Task) => void;
  hideInlineTasks?: boolean;
}) {
  const qc = useQueryClient();
  const [approvalNote, setApprovalNote] = useState("");
  const [showReject, setShowReject] = useState(false);
  const [rejectReason, setRejectReason] = useState("operator rejected");
  const projectColor = colorFor(card.project);
  const ageLabel = formatAgeMinutes(card.age_minutes);

  const invalidate = () => qc.invalidateQueries({ queryKey: ["sprint-board"] });

  const approve = useMutation({
    mutationFn: async () => {
      const r = await fetch(`/api/decisions/${card.decision_id}/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: approvalNote.trim() || undefined }),
      });
      if (!r.ok) throw new Error(`approve failed (${r.status})`);
      return await r.json() as { warning?: string };
    },
    // #227: show the approved state at once, then always refetch. The old
    // code skipped the refetch whenever the response carried a warning, so
    // the card kept its pre-approval look.
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: ["sprint-board"] });
      qc.setQueriesData<Board>({ queryKey: ["sprint-board"] }, (old) =>
        withApproved(old, card.decision_id),
      );
    },
    onSettled: () => {
      void invalidate();
    },
  });
  const reject = useMutation({
    mutationFn: async (reason: string) => {
      const r = await fetch(`/api/decisions/${card.decision_id}/reject`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason }),
      });
      if (!r.ok) throw new Error(`reject failed (${r.status})`);
    },
    onSuccess: invalidate,
  });
  const merge = useMutation({
    mutationFn: async () => {
      const r = await fetch(`/api/work-items/${card.decision_id}/merge`, { method: "POST" });
      if (!r.ok) {
        const body = await r.json().catch(() => ({}));
        throw new Error(body.reason ?? body.error ?? `merge failed (${r.status})`);
      }
    },
    onSuccess: invalidate,
  });

  const busy = approve.isPending || reject.isPending || merge.isPending || Boolean(approve.data?.warning);
  const errMsg = approve.error?.message ?? reject.error?.message ?? merge.error?.message;
  const owner = primaryOwner(card);
  // #293: once the Decision is resolved, its stored proposal body still
  // pleads for approval — render it without that stale section.
  // #399: the body is rendered from the frozen structured plan (the same
  // artefact the condensed cards list and execution consumes), never from
  // the independently stored markdown, so the two can no longer disagree.
  const proposal = proposalBodyFor(card);
  const proposalBody = stripApprovalSection(proposal.body, card.decision_status);

  return (
    <li
      className={`row-in relative rounded-lg border border-[var(--line)] bg-[var(--bg-elevated)] p-3 transition-shadow hover:border-[var(--accent)]/40 ${
        card.stalled ? "ring-1 ring-[var(--state-warn)]/50" : ""
      }`}
    >
      <span
        className="pointer-events-none absolute inset-y-2 left-0 w-0.5 rounded-full"
        style={{ background: projectColor, opacity: 0.85 }}
      />
      <div className="flex items-start gap-2">
        <Avatar seed={card.avatar_seed} size={28} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-[10px] text-[var(--text-muted)]">
            <span>{card.project}</span>
            <span>·</span>
            <span>{card.proposer_display_name ?? prettyRole(card.proposer_role ?? "system")}</span>
            {owner && (
              <span
                className="rounded bg-[var(--bg-surface)] px-1.5 py-0.5 text-[9px] font-medium uppercase tracking-wider text-[var(--text-primary)]"
                title={`Owner: ${owner}`}
              >
                👤 {owner}
              </span>
            )}
            <PriorityPill priority={card.priority} expedited={card.expedited} />
            <RiskPill risk={card.risk} />
            {card.has_devils_advocate && <Pill label="DA" tone="audit" />}
            {card.has_security_review && <Pill label="SEC" tone="audit" />}
            {card.ci_conclusion && card.ci_conclusion !== "success" && (
              <Pill label={`CI ${card.ci_conclusion}`} tone={card.ci_conclusion === "failure" ? "danger" : "muted"} />
            )}
            <Pill label={card.review_status_label ?? "Not in review"} tone={toneForReview(card.review_status)} />
          </div>
          <ExpandableText
            text={card.summary}
            max={90}
            className="mt-0.5 block text-xs font-medium text-[var(--text-primary)]"
          />
          {card.structured_plan?.goal && (
            <ExpandableText
              text={`🎯 ${card.structured_plan.goal}`}
              max={140}
              className="mt-1 block rounded-md border-l-2 border-[var(--accent)]/60 bg-[var(--bg-surface)]/60 px-2 py-1 text-[11px] font-medium leading-snug text-[var(--text-primary)]"
            />
          )}
          <GoalSourceChip plan={card.structured_plan} />
          {card.sprint_number !== null && (
            <div className="mt-1 text-[10px] font-medium uppercase tracking-wider text-[var(--accent)]">
              Sprint {card.sprint_number}
            </div>
          )}
          <AuditChip
            decisionId={card.decision_id}
            repoUrl={card.pr_url ? card.pr_url.replace(/\/pull\/\d+.*$/, "") : null}
          />
          <SubtaskProgress tasks={card.tasks} />
          {(card.rationale || proposalBody) && (
            <details className="mt-2 text-xs">
              <summary className="cursor-pointer text-[var(--accent)]">View proposal</summary>
              <p
                role="status"
                className="mt-2 border-l-2 border-[var(--accent)]/60 bg-[var(--bg-surface)]/60 px-2 py-1 font-medium text-[var(--text-primary)]"
              >
                {decisionStatusLine(card)}
              </p>
              {card.rationale && (
                <p className="mt-2 whitespace-pre-wrap break-words">{card.rationale}</p>
              )}
              <p className="mt-2 text-[10px] text-[var(--text-muted)]">
                {proposalIdentity(card)}
              </p>
              {proposal.conversation && (
                <div className="mt-2 whitespace-pre-wrap break-words">{proposal.conversation}</div>
              )}
              {proposalBody && (
                <div className="mt-2 whitespace-pre-wrap break-words">{proposalBody}</div>
              )}
            </details>
          )}
          {card.structured_plan && !hideInlineTasks && (
            <StructuredPlanMini card={card} onTaskSelect={onTaskSelect} />
          )}
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-[var(--text-muted)]">
            <span>{ageLabel}</span>
            <CardPRList card={card} />
          </div>
          {card.live_crew && (
            <div
              className="mt-2 flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[10px] text-emerald-200"
              title={`run_id: ${card.live_crew.run_id}`}
            >
              <span className="relative inline-flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400/60" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-400" />
              </span>
              <span>
                <span className="font-medium">{prettyRole(card.live_crew.crew)} crew</span> running ·{" "}
                {liveDuration(card.live_crew.started_at)}
                {card.live_crew.agents.length > 0 && (
                  <span className="text-emerald-200/70">
                    {" "}· {card.live_crew.agents.map(prettyRole).join(", ")}
                  </span>
                )}
              </span>
            </div>
          )}
          {!card.live_crew && card.column === "approved" && (
            <PickupLine card={card} />
          )}
          {card.sync_error && card.pr_url && (
            <p
              role="status"
              className="mt-2 rounded-md border border-[var(--state-warn)]/45 bg-[var(--state-warn)]/10 px-2 py-1 text-[10px] text-[var(--text-primary)]"
              title={card.sync_error}
            >
              PR status couldn&apos;t be refreshed, so it may be out of date: {card.sync_error}
            </p>
          )}
          {(card.pr_url || card.iteration_count > 0 || card.column === "review" || card.column === "in_progress") && (
            <ReviewTrail card={card} />
          )}
          {card.notification_error && (
            <p
              role="status"
              className="mt-2 rounded-md border border-[var(--state-danger)]/45 bg-[var(--state-danger)]/10 px-2 py-1 text-[10px] text-[var(--text-primary)]"
              title={card.notification_error}
            >
              Owner notification failed: nobody was emailed about this proposal. It is
              waiting on you here.
            </p>
          )}
          {card.column === "awaiting_you" && (
            <label className="mt-2 block text-xs text-[var(--text-muted)]">
              Optional note for the engineer
              <textarea
                value={approvalNote}
                onChange={(event) => setApprovalNote(event.target.value)}
                maxLength={4000}
                rows={2}
                className="mt-1 w-full rounded border border-[var(--line)] bg-[var(--bg-surface)] p-2 text-[var(--text-primary)]"
              />
            </label>
          )}
          {/* Action row — only renders when there is something to do */}
          {(card.column === "awaiting_you" || card.can_auto_merge) && (
            <div className="mt-2 flex items-center gap-1.5">
              {card.column === "awaiting_you" && (
                <>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => approve.mutate()}
                    className="rounded-md bg-[var(--state-success)]/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--state-success)] hover:bg-[var(--state-success)]/25 disabled:opacity-40"
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setShowReject(true)}
                    className="rounded-md bg-[var(--state-danger)]/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--state-danger)] hover:bg-[var(--state-danger)]/25 disabled:opacity-40"
                  >
                    Reject
                  </button>
                </>
              )}
              {card.can_auto_merge && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => merge.mutate()}
                  className="rounded-md bg-[var(--accent)]/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--accent)] hover:bg-[var(--accent)]/25 disabled:opacity-40"
                >
                  Auto-merge
                </button>
              )}
            </div>
          )}
          {showReject && card.column === "awaiting_you" && (
            <div className="mt-2 rounded-md border border-[var(--state-danger)]/40 bg-[var(--state-danger)]/5 p-2">
              <label className="block text-xs text-[var(--text-muted)]">
                Reason for rejecting?
                <input
                  type="text"
                  value={rejectReason}
                  onChange={(event) => setRejectReason(event.target.value)}
                  maxLength={500}
                  className="mt-1 w-full rounded border border-[var(--line)] bg-[var(--bg-surface)] p-1.5 text-[var(--text-primary)]"
                />
              </label>
              <div className="mt-1.5 flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => reject.mutate(rejectReason.trim() || "operator rejected")}
                  className="rounded-md bg-[var(--state-danger)]/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--state-danger)] hover:bg-[var(--state-danger)]/25 disabled:opacity-40"
                >
                  Confirm reject
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setShowReject(false)}
                  className="rounded-md bg-[var(--bg-surface)] px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)] hover:text-[var(--text-primary)] disabled:opacity-40"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
          {errMsg && (
            <div className="mt-1 text-[10px] text-[var(--state-danger)]">{errMsg}</div>
          )}
          {approve.data?.warning && (
            <div role="alert" className="mt-1 text-xs text-[var(--state-danger)]">
              {approve.data.warning} Reload to see the saved approval.
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

// Whether the viewer is the founder decides which pickup path applies (#201).
const ViewerIsFounder = createContext(false);

function PickupLine({ card }: { card: SprintCard }) {
  const viewerIsFounder = useContext(ViewerIsFounder);
  const notice = pickupNotice(card, viewerIsFounder);
  const toneClass =
    notice.tone === "danger"
      ? "border-[var(--state-danger)]/45 bg-[var(--state-danger)]/10 text-[var(--text-primary)]"
      : notice.tone === "warn"
        ? "border-[var(--state-warn)]/45 bg-[var(--state-warn)]/10 text-[var(--text-primary)]"
        : "border-[var(--line)] bg-[var(--bg-surface)]/65 text-[var(--text-muted)]";
  return (
    <div
      role={notice.tone === "danger" ? "status" : undefined}
      className={`mt-2 rounded-md border px-2 py-1 text-[10px] ${toneClass}`}
      title={notice.title}
    >
      {notice.text}
      {viewerIsFounder && card.expedited && (
        <span className="text-[var(--text-muted)]/75">
          {" "}· requested by {prettyRole(card.requested_by_role ?? "leadership")}
        </span>
      )}
    </div>
  );
}

function SubtaskProgress({ tasks }: { tasks: Task[] }) {
  const active = tasks.filter((t) => t.status !== "cancelled");
  if (active.length === 0) return null;
  const done = active.filter((t) => t.status === "done").length;
  const pct = Math.round((done / active.length) * 100);
  const allDone = done === active.length;
  return (
    <div className="mt-1.5" title={`${done} of ${active.length} subtasks done`}>
      <div className="mb-0.5 flex items-center justify-between text-[9px] uppercase tracking-wider text-[var(--text-muted)]">
        <span>subtasks</span>
        <span className="tabular-nums">
          {done}/{active.length} done
        </span>
      </div>
      <div className="h-1 overflow-hidden rounded-full bg-[var(--line)]">
        <div
          className="h-full rounded-full"
          style={{
            width: `${pct}%`,
            background: allDone ? "var(--state-success)" : "var(--accent)",
          }}
        />
      </div>
    </div>
  );
}

function ReviewTrail({ card }: { card: SprintCard }) {
  const reviewers = card.reviewers ?? [];
  const plan = cardPlan(card, Date.now());
  return (
    <div className="mt-2 rounded-md border border-[var(--line)] bg-[var(--bg-surface)]/65 p-2">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
            crew loop
          </div>
          <div className="mt-0.5 text-[10px] leading-snug text-[var(--text-primary)]">
            {card.crew_last_action ?? "Waiting for the PR to reach crew review."}
          </div>
        </div>
        {card.iteration_count > 0 && (
          <span
            className="shrink-0 rounded bg-[var(--state-warn)]/15 px-1.5 py-0.5 text-[9px] uppercase tracking-wider text-[var(--state-warn)]"
            title={card.last_failure_kind ?? undefined}
          >
            iter {card.iteration_count}
            {card.last_failure_kind && (
              <span className="ml-1 normal-case opacity-80">
                · {formatFailureKind(card.last_failure_kind)}
              </span>
            )}
          </span>
        )}
      </div>
      {plan && (
        <div
          data-card-plan={plan.who}
          className={`mt-2 rounded border px-2 py-1.5 text-[10px] leading-snug ${
            plan.who === "owner"
              ? "border-[var(--state-danger)]/50 bg-[var(--state-danger)]/10 text-[var(--text-primary)]"
              : "border-[var(--line)] text-[var(--text-primary)]"
          }`}
        >
          <span className="font-medium uppercase tracking-wider text-[var(--text-muted)]">
            {plan.who === "owner" ? "Your move" : plan.who === "crew" ? "Crew's plan" : "Status"}
          </span>
          <div className="mt-0.5">{plan.line}</div>
          {plan.staleNote && <div className="mt-1 text-[var(--state-warn)]">{plan.staleNote}</div>}
        </div>
      )}
      <div className="mt-2 grid grid-cols-3 gap-1.5">
        {reviewers.map((reviewer) => (
          <ReviewerChip key={`${card.decision_id}-${reviewer.role}`} reviewer={reviewer} />
        ))}
      </div>
    </div>
  );
}

function CardPRList({ card }: { card: SprintCard }) {
  // Collect every PR linked from this card — both the legacy
  // decision-level PR and any per-task PRs (which is the norm now that
  // refinement assigns one PR per task). Dedupe by pr_number so the
  // legacy + per-task pointers don't double-render.
  const seen = new Set<number>();
  const items: Array<{ url: string; number: number }> = [];
  if (card.pr_url && card.pr_number !== null) {
    seen.add(card.pr_number);
    items.push({ url: card.pr_url, number: card.pr_number });
  }
  for (const t of card.tasks) {
    if (t.pr_url && t.pr_number !== null && !seen.has(t.pr_number)) {
      seen.add(t.pr_number);
      items.push({ url: t.pr_url, number: t.pr_number });
    }
  }
  if (items.length === 0) return null;
  return (
    <>
      {items.map((p) => (
        <a
          key={p.number}
          href={p.url}
          target="_blank"
          rel="noreferrer"
          className="rounded border border-[var(--line)] px-1.5 py-0.5 font-mono hover:border-[var(--accent)]/40 hover:text-[var(--text-primary)]"
        >
          #{p.number}
        </a>
      ))}
    </>
  );
}

function StructuredPlanMini({
  card,
  onTaskSelect,
}: {
  card: SprintCard;
  onTaskSelect: (task: Task) => void;
}) {
  if (!card.structured_plan) return null;
  type SectionKey = "features" | "bugs" | "tech_debt" | "ops" | "docs";
  const sections: Array<[string, SectionKey]> = [
    ["Features", "features"],
    ["Bugs", "bugs"],
    ["Tech debt", "tech_debt"],
    ["Ops", "ops"],
    ["Docs", "docs"],
  ];
  // Plan item title → best-match Task. Exact (case-insensitive) match wins;
  // otherwise the first task whose title contains or is contained by the
  // plan item title (handles refinement prefixes like "[Parent] step 1"
  // and the operator-visible bug where many rows were un-clickable).
  function findTask(planTitle: string): Task | undefined {
    const needle = planTitle.toLowerCase().trim();
    const exact = card.tasks.find((t) => t.title.toLowerCase().trim() === needle);
    if (exact) return exact;
    return card.tasks.find((t) => {
      const hay = t.title.toLowerCase();
      return hay.includes(needle) || needle.includes(hay);
    });
  }
  return (
    <div className="mt-2 rounded-md border border-[var(--line)] bg-[var(--bg-surface)]/70 p-2">
      <div className="line-clamp-2 text-[10px] leading-snug text-[var(--text-muted)]">
        Goal: {card.structured_plan.goal}
      </div>
      {roadmapLine(card.structured_plan) && (
        <div className="mt-0.5 text-[10px] text-[var(--text-muted)]">
          {roadmapLine(card.structured_plan)}
        </div>
      )}
      <div className="mt-2 space-y-1.5">
        {sections.map(([label, key]) => {
          const items: PlanItem[] = card.structured_plan?.[key] ?? [];
          if (!Array.isArray(items) || items.length === 0) return null;
          return (
            <div key={key}>
              <div className="text-[9px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                {label} ({items.length})
              </div>
              <ul className="mt-1 space-y-1">
                {items.slice(0, 3).map((item) => {
                  const task = findTask(item.title);
                  const isUnassigned = task?.status === "unassigned";
                  const ownerLabel = task?.owner_display_name
                    ? task.owner_display_name
                    : isUnassigned
                      ? "no owner — picked up automatically"
                      : null;
                  const subtaskCount = (item.subtasks || []).length;
                  return (
                    <li key={`${key}-${item.title}`}>
                      <button
                        type="button"
                        disabled={!task}
                        onClick={() => task && onTaskSelect(task)}
                        className={`flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-[10px] text-[var(--text-primary)] disabled:cursor-default disabled:opacity-80 ${
                          isUnassigned
                            ? "border border-dashed border-amber-300 bg-amber-50/60"
                            : "bg-white/70"
                        }`}
                        title={ownerLabel ? `${item.rationale}\nOwner: ${ownerLabel}` : item.rationale}
                      >
                        <span className="min-w-0 flex-1 truncate">
                          {item.title}
                          {subtaskCount > 0 && (
                            <span className="ml-1 text-[9px] text-[var(--text-muted)]">
                              +{subtaskCount} subtask{subtaskCount === 1 ? "" : "s"}
                            </span>
                          )}
                        </span>
                        <WarRoomChip priority={item.war_room_priority} />
                        <MilestoneChip chip={milestoneChip(card.structured_plan, item)} />
                        <span className="rounded bg-[var(--bg-surface)] px-1 font-mono text-[9px] uppercase text-[var(--text-muted)]">
                          {item.estimated_effort}
                        </span>
                        {task && (
                          <span
                            className={`rounded px-1 text-[9px] uppercase ${
                              isUnassigned
                                ? "bg-amber-100 text-amber-800"
                                : "bg-sky-50 text-[var(--accent)]"
                            }`}
                          >
                            {isUnassigned ? "backlog" : task.status}
                          </span>
                        )}
                        {ownerLabel && (
                          <span
                            className={`truncate rounded px-1 text-[9px] ${
                              isUnassigned
                                ? "text-amber-800"
                                : "text-[var(--text-muted)]"
                            }`}
                            style={{ maxWidth: "8rem" }}
                          >
                            {isUnassigned ? "⏳" : "👤"} {ownerLabel}
                          </span>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function MilestoneChip({ chip }: { chip: { label: string; offRoadmap: boolean } | null }) {
  if (!chip) return null;
  return (
    <span
      className={`truncate rounded px-1 text-[9px] ${
        chip.offRoadmap
          ? "border border-dashed border-[var(--line)] text-[var(--text-muted)]"
          : "bg-violet-50 text-violet-800"
      }`}
      style={{ maxWidth: "7rem" }}
      title={chip.offRoadmap ? "Not part of the project direction's milestones" : `Milestone: ${chip.label}`}
    >
      {chip.label}
    </span>
  );
}

function ReviewerChip({ reviewer }: { reviewer: SprintReviewer }) {
  const tone = toneForReviewer(reviewer.status);
  return (
    <div
      className="min-w-0 rounded border px-1.5 py-1"
      style={{
        borderColor: tone.border,
        background: tone.bg,
      }}
      title={reviewer.detail}
    >
      <div className="flex items-center gap-1 text-[9px] font-medium uppercase tracking-wider" style={{ color: tone.fg }}>
        <span>{statusMark(reviewer.status)}</span>
        <span className="truncate">{reviewer.label}</span>
      </div>
      <div className="mt-0.5 truncate text-[9px] text-[var(--text-muted)]">{reviewer.detail}</div>
    </div>
  );
}

function RiskPill({ risk }: { risk: "low" | "medium" | "high" }) {
  const tone = risk === "high" ? "danger" : risk === "medium" ? "warn" : "success";
  return <Pill label={risk} tone={tone} />;
}

function PriorityPill({
  priority,
  expedited,
}: {
  priority: SprintCard["priority"];
  expedited: boolean;
}) {
  const tone = priority === "p1" ? "danger" : priority === "p2" ? "warn" : "muted";
  return <Pill label={expedited ? `${priority} fast` : priority} tone={tone} />;
}

function Pill({
  label,
  tone,
}: {
  label: string;
  tone: "success" | "warn" | "danger" | "audit" | "muted";
}) {
  const styles: Record<typeof tone, { bg: string; fg: string }> = {
    success: { bg: "color-mix(in srgb, var(--state-success) 16%, transparent)", fg: "var(--state-success)" },
    warn: { bg: "color-mix(in srgb, var(--state-warn) 16%, transparent)", fg: "var(--state-warn)" },
    danger: { bg: "color-mix(in srgb, var(--state-danger) 16%, transparent)", fg: "var(--state-danger)" },
    audit: { bg: "color-mix(in srgb, var(--role-audit) 16%, transparent)", fg: "var(--role-audit)" },
    muted: { bg: "var(--bg-surface)", fg: "var(--text-muted)" },
  };
  const s = styles[tone];
  return (
    <span
      className="rounded px-1.5 py-0.5 text-[9px] font-medium uppercase tracking-wider"
      style={{ background: s.bg, color: s.fg }}
    >
      {label}
    </span>
  );
}

function liveDuration(startedAtIso: string, now: number = Date.now()): string {
  const elapsed = Math.max(0, now - new Date(startedAtIso).getTime());
  const totalSec = Math.round(elapsed / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const min = Math.floor(totalSec / 60);
  const sec = totalSec % 60;
  if (min < 60) return sec ? `${min}m ${sec}s` : `${min}m`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin ? `${hr}h ${remMin}m` : `${hr}h`;
}

function toneForReview(status: SprintCard["review_status"]): "success" | "warn" | "danger" | "audit" | "muted" {
  switch (status) {
    case "crew_approved":
    case "merged":
      return "success";
    case "changes_requested":
      return "danger";
    case "rejected":
      return "danger";
    case "superseded":
    case "closed":
    case "timed_out":
    case "fix_queued":
    case "needs_operator":
      return "warn";
    case "crew_reviewing":
    case "ci_running":
      return "audit";
    default:
      return "muted";
  }
}

function toneForReviewer(status: SprintReviewer["status"]): { bg: string; fg: string; border: string } {
  switch (status) {
    case "approved":
      return {
        bg: "color-mix(in srgb, var(--state-success) 10%, transparent)",
        fg: "var(--state-success)",
        border: "color-mix(in srgb, var(--state-success) 30%, var(--line))",
      };
    case "changes_requested":
    case "blocked":
      return {
        bg: "color-mix(in srgb, var(--state-danger) 10%, transparent)",
        fg: "var(--state-danger)",
        border: "color-mix(in srgb, var(--state-danger) 30%, var(--line))",
      };
    case "reviewing":
      return {
        bg: "color-mix(in srgb, var(--role-audit) 10%, transparent)",
        fg: "var(--role-audit)",
        border: "color-mix(in srgb, var(--role-audit) 30%, var(--line))",
      };
    default:
      return {
        bg: "transparent",
        fg: "var(--text-muted)",
        border: "var(--line)",
      };
  }
}

function statusMark(status: SprintReviewer["status"]): string {
  switch (status) {
    case "approved":
      return "✓";
    case "changes_requested":
      return "!";
    case "blocked":
      return "×";
    case "reviewing":
      return "…";
    case "not_run":
      return "–";
    default:
      return "○";
  }
}

function truncate(s: string, max: number): string {
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}

function formatAgeMinutes(minutes: number): string {
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${Math.round(minutes)}m ago`;
  const hours = minutes / 60;
  if (hours < 24) return `${Math.round(hours)}h ago`;
  const days = hours / 24;
  return `${Math.round(days)}d ago`;
}

function JargonLegend() {
  // Short glossary for the chips and labels scattered through the board.
  // Kept inline (not a tooltip-per-chip) so investors / new operators can
  // scan the whole vocabulary at a glance.
  const items: Array<{ term: string; meaning: string }> = [
    { term: "low / medium / high", meaning: "Risk level of the change. Drives reviewer set + auto-merge eligibility." },
    { term: "p1 / p2 / p3", meaning: "Priority. p1 = exec/board ask, p2 = principal/PM ask, p3 = default." },
    { term: "DA", meaning: "Devil's Advocate ran on this plan and surfaced a critique." },
    { term: "SEC", meaning: "Security Champion review attached (auto for risk ≥ medium)." },
    { term: "Changes requested", meaning: "A crew reviewer asked for fixes; owner agent is iterating in-place." },
    { term: "iter N · ci|conflict|review", meaning: "Owner agent has re-dispatched N times. Tag explains why (CI fail / merge conflict / reviewer fix)." },
    { term: "⚡ expedited", meaning: "Bypasses the slow approval lane (exec request or auto-fix)." },
  ];
  return (
    <section className="mt-6 rounded-lg border border-[var(--line)] bg-[var(--bg-canvas)] p-3">
      <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
        Legend
      </div>
      <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 text-[11px] sm:grid-cols-2 lg:grid-cols-3">
        {items.map((item) => (
          <div key={item.term} className="flex gap-2">
            <dt className="shrink-0 font-mono text-[var(--text-primary)]">{item.term}</dt>
            <dd className="text-[var(--text-muted)]">— {item.meaning}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function formatFailureKind(kind: string): string {
  switch (kind) {
    case "ci_failure":
      return "ci";
    case "merge_conflict":
      return "conflict";
    case "review_changes_requested":
      return "review";
    default:
      return kind;
  }
}
