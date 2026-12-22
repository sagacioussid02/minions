"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

type ProjectGuidance = { project: string; name: string; guidance: string };

async function loadGuidance(): Promise<{ projects: ProjectGuidance[] }> {
  const response = await fetch("/api/guidance", { cache: "no-store" });
  if (!response.ok) throw new Error("Could not load project guidance.");
  return response.json();
}

export function GuidancePanel() {
  const query = useQuery({ queryKey: ["project-guidance"], queryFn: loadGuidance });
  const [selected, setSelected] = useState<string | null>(null);
  if (query.isError) {
    return <p role="alert" className="text-xs text-[var(--state-danger)]">{query.error.message}</p>;
  }
  if (!query.data) return <p className="mt-2 text-xs text-[var(--text-muted)]">Loading your guidance…</p>;
  if (!query.data.projects.length) {
    return <p className="mt-2 text-sm text-[var(--text-muted)]">Add a project to give your crew instructions.</p>;
  }
  const project = pickProject(query.data.projects, selected) ?? query.data.projects[0];
  return (
    <div>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        Guidance applies to future plans until changed. Proposed work still requires approval.
      </p>
      <label className="mt-3 block text-xs text-[var(--text-muted)]">
        Project
        <select
          value={project.project}
          onChange={(event) => { setSelected(event.target.value); }}
          className="mt-1 w-full rounded border border-[var(--line)] bg-[var(--bg-surface)] p-2 text-[var(--text-primary)]"
        >
          {query.data.projects.map((p) => (
            <option key={p.project} value={p.project}>{p.name}</option>
          ))}
        </select>
      </label>
      <GuidanceEditor key={project.project} project={project} />
    </div>
  );
}

function GuidanceEditor({ project }: { project: ProjectGuidance }) {
  const [guidance, setGuidance] = useState(project.guidance);
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: async () => {
      const response = await fetch("/api/guidance", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project: project.project, guidance }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({})) as { error?: string };
        throw new Error(body.error ?? "Could not save guidance.");
      }
    },
    onSuccess: () => {
      setGuidance(guidance.trim());
      void qc.invalidateQueries({ queryKey: ["project-guidance"] });
    },
  });
  return (
    <form className="mt-3" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
      <label className="block text-xs text-[var(--text-muted)]">
        Instructions for {project.name}
        <textarea
          value={guidance}
          onChange={(event) => { setGuidance(event.target.value); save.reset(); }}
          maxLength={4000}
          // #243: grow with the instruction so all of it is visible.
          rows={guidanceRows(guidance)}
          disabled={save.isPending}
          className="mt-1 w-full rounded border border-[var(--line)] bg-[var(--bg-surface)] p-2 text-[var(--text-primary)]"
        />
      </label>
      <button type="submit" disabled={save.isPending} className="mt-1 text-xs text-[var(--accent)] disabled:opacity-40">
        {save.isPending ? "Saving…" : "Save guidance"}
      </button>
      {save.isSuccess && <p role="status" className="mt-1 text-xs">Saved for future planning.</p>}
      {save.isError && <p role="alert" className="mt-1 text-xs text-[var(--state-danger)]">{save.error.message}</p>}
    </form>
  );
}

/**
 * The project the card shows: the owner's pick while it is still
 * registered, otherwise the first registered project. Null only when the
 * tenant has no registered projects at all.
 */
export function pickProject(
  projects: ProjectGuidance[],
  selected: string | null,
): ProjectGuidance | null {
  if (!projects.length) return null;
  return projects.find((p) => p.project === selected) ?? projects[0];
}

/** Enough rows to show the whole instruction, between 3 and 16. */
export function guidanceRows(text: string, charsPerLine = 48): number {
  const lines = text
    .split("\n")
    .reduce((n, line) => n + Math.max(1, Math.ceil(line.length / charsPerLine)), 0);
  return Math.min(16, Math.max(3, lines));
}
