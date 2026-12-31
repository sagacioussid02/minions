"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Report today's value for one outcome KPI, with its unit and an optional target. */
export function OutcomeControls({
  project,
  kpiKey,
  unit,
  target,
  active,
}: {
  project: string;
  kpiKey: string;
  unit: string;
  target: number | null;
  active: boolean;
}) {
  const router = useRouter();
  const [value, setValue] = useState("");
  const [unitText, setUnitText] = useState(unit);
  const [targetText, setTargetText] = useState(target === null ? "" : String(target));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function post(url: string, body: Record<string, unknown>) {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ project, key: kpiKey, ...body }),
      });
      if (!res.ok) setError(((await res.json().catch(() => null)) as { error?: string } | null)?.error ?? "Could not save");
      else {
        setValue("");
        router.refresh();
      }
    } finally {
      setBusy(false);
    }
  }

  const reported = Number(value);
  const canReport = value.trim() !== "" && Number.isFinite(reported);
  const t = targetText.trim() === "" ? null : Number(targetText);
  const targetOk = t === null || Number.isFinite(t);
  const input = "rounded border border-[var(--line)] bg-transparent px-1 py-0.5 text-[var(--text-primary)]";
  const btn = "rounded border border-[var(--line)] px-2 py-0.5 disabled:opacity-40";
  return (
    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
      <label className="flex items-center gap-1 text-[var(--text-muted)]">
        Value
        <input value={value} onChange={(e) => setValue(e.target.value)} inputMode="decimal" aria-label={`Value for ${kpiKey}`} className={`w-20 ${input}`} />
      </label>
      <label className="flex items-center gap-1 text-[var(--text-muted)]">
        Unit
        <input value={unitText} onChange={(e) => setUnitText(e.target.value)} maxLength={20} aria-label={`Unit for ${kpiKey}`} className={`w-20 ${input}`} />
      </label>
      <button type="button" disabled={busy || !canReport} onClick={() => post("/api/kpis/report", { value: reported, unit: unitText.trim() })} className={`${btn} text-[var(--text-primary)]`}>
        Report
      </button>
      <label className="flex items-center gap-1 text-[var(--text-muted)]">
        Target
        <input value={targetText} onChange={(e) => setTargetText(e.target.value)} inputMode="decimal" aria-label={`Target for ${kpiKey}`} className={`w-20 ${input}`} />
      </label>
      <button type="button" disabled={busy || !targetOk || t === target} onClick={() => post("/api/kpis", { target: t })} className={`${btn} text-[var(--text-primary)]`}>
        Save target
      </button>
      <button type="button" disabled={busy} onClick={() => post("/api/kpis", { active: !active })} className={`${btn} text-[var(--text-muted)]`}>
        {active ? "Turn off" : "Turn on"}
      </button>
      {error && <span role="alert" className="text-[var(--danger,#c0392b)]">{error}</span>}
    </div>
  );
}
