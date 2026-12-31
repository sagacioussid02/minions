"use client";

import { useEffect, useMemo, useReducer } from "react";
import type { PresencePatch } from "@/lib/lively-home";
import type { AgentState } from "@/lib/schemas";

/**
 * Live presence overlay via SSE (`/api/presence/stream`). Deliberately thin:
 * it does NOT replace the Floor's existing polled `AgentState[]` fetch (that
 * stays the source of truth for cost/seats/recent_events/roster scaffold) —
 * this only tracks per-agent status/detail patches so the UI can flip a card
 * to "blocked"/"reviewing" within seconds instead of waiting up to 3s for
 * the next full poll. See openspec/changes/live-presence-and-capacity.
 *
 * Freshness (#797 r4): every patch is stamped with its receipt time
 * (`observedAt`) so applyPresenceOverlay can fence out patches older
 * than the polled snapshot they would overwrite, and a transport error
 * CLEARS the overlay outright — a patch that predates a disconnect
 * must never linger across the reconnect and erase a run the poll has
 * since seen. The reconnect's fresh `init` frame repopulates the map.
 */

export interface PresenceFeed {
  /** Latest status/detail/in_flight per agent id, from `init` + deltas. */
  byId: Map<string, PresencePatch>;
  /** "live" / "reconnecting…" while connected, null before the first frame. */
  transportLabel: string | null;
  lastHeartbeatAt: number;
}

type Action =
  | { kind: "init"; agents: AgentState[] }
  | { kind: "update"; agents: AgentState[] }
  | { kind: "heartbeat" }
  | { kind: "transport_error" };

interface State {
  byId: Map<string, PresencePatch>;
  lastHeartbeatAt: number;
  transportError: boolean;
  connected: boolean;
}

function reducer(state: State, action: Action): State {
  switch (action.kind) {
    case "init": {
      const observedAt = Date.now();
      const byId = new Map(
        action.agents.map((a) => [a.id, pick(a, observedAt)] as const),
      );
      return { byId, lastHeartbeatAt: observedAt, transportError: false, connected: true };
    }
    case "update": {
      const observedAt = Date.now();
      const byId = new Map(state.byId);
      for (const a of action.agents) byId.set(a.id, pick(a, observedAt));
      return { ...state, byId, lastHeartbeatAt: observedAt, transportError: false };
    }
    case "heartbeat":
      return { ...state, lastHeartbeatAt: Date.now(), transportError: false };
    case "transport_error":
      // Drop every held patch: while disconnected the poll is the only
      // truth, and the reconnect's init frame rebuilds the overlay
      // from current state. Keeping pre-disconnect patches let a stale
      // "available" erase a newer polled run (#797 r4).
      return { ...state, byId: new Map(), transportError: true };
  }
}

function pick(a: AgentState, observedAt: number): PresencePatch {
  return { status: a.status, detail: a.detail, in_flight: a.in_flight, observedAt };
}

export function usePresenceFeed(enabled = true): PresenceFeed {
  const [state, dispatch] = useReducer(reducer, {
    byId: new Map(),
    lastHeartbeatAt: 0,
    transportError: false,
    connected: false,
  });

  useEffect(() => {
    if (!enabled) return;
    if (typeof window === "undefined" || typeof EventSource === "undefined") return;

    let es: EventSource | null = null;
    const open = () => {
      es = new EventSource("/api/presence/stream");
      es.addEventListener("init", (e) => {
        try {
          const agents = JSON.parse((e as MessageEvent).data) as AgentState[];
          dispatch({ kind: "init", agents });
        } catch (err) {
          console.error("presence init parse failed", err);
        }
      });
      es.addEventListener("presence_update", (e) => {
        try {
          const agents = JSON.parse((e as MessageEvent).data) as AgentState[];
          dispatch({ kind: "update", agents });
        } catch (err) {
          console.error("presence update parse failed", err);
        }
      });
      es.addEventListener("heartbeat", () => dispatch({ kind: "heartbeat" }));
      es.addEventListener("error", () => dispatch({ kind: "transport_error" }));
    };
    // The server queries the database for as long as this is open, so a tab
    // nobody is looking at must not hold it.
    const sync = () => {
      if (document.hidden) {
        es?.close();
        es = null;
      } else if (!es) {
        open();
      }
    };
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => {
      document.removeEventListener("visibilitychange", sync);
      es?.close();
    };
  }, [enabled]);

  const transportLabel = useMemo(() => {
    if (!state.connected) return null;
    return state.transportError ? "reconnecting…" : "live";
  }, [state.connected, state.transportError]);

  return { byId: state.byId, transportLabel, lastHeartbeatAt: state.lastHeartbeatAt };
}
