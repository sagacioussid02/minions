"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import WORDS from "@/lib/generated/project-settings-wording.json";
import { MERGE_CHOICES, RISKS, SPRINT_PLAN_CHOICES, type SettingsChange } from "@/lib/settings-input";
import { historyActor } from "@/lib/history-actor";
import {
  consentState,
  PLANNING_CADENCE_MAX_HOURS,
  PLANNING_CADENCE_MIN_HOURS,
  type LoadedSettings,
  type SettingsChangeLine,
} from "@/lib/settings";

const btn =
  "rounded-md border border-[var(--line)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-50";

const PATH_LABEL: Record<string, string> = {
  "permissions.merge": "Merges",
  "permissions.sprint_plans": "Sprint plans",
  "permissions.direction": "Direction",
  "permissions.issues.auto_approve": "Issues filed ready",
  "permissions.issues.never_auto_approve": "Issues that always come to you",
  "permissions.consent": "Consent",
  "storage.mode": "Storage",
  "intent.vision": "Vision",
  "intent.targets": "Targets",
  "intent.sprint_goals": "Sprint goals",
  planning_cadence_hours: "Planning cadence",
  "team.preset": "Team",
  "team.engineers": "Engineers",
  "team.manager": "Engineering Manager seat",
  "team.security": "Security seat",
  "team.ui_healthchecker": "UI Healthchecker seat",
};

function day(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toISOString().slice(0, 10);
}

/** One history value in words. */
function said(path: string, v: unknown): string {
  if (v === null || v === undefined) return "none";
  if (path === "permissions.merge") return (WORDS.merge as Record<string, string>)[String(v)] ?? String(v);
  if (path === "storage.mode") return v === "minions_default" ? "Minions' database" : String(v);
  if (path === "permissions.sprint_plans")
    return (WORDS.sprint_plans as Record<string, string>)[String(v)] ?? String(v);
  if (path === "permissions.consent" && typeof v === "object") {
    const c = v as { expires_at?: string; paused?: boolean };
    return c.paused ? "paused" : `given until ${day(c.expires_at)}`;
  }
  if (path === "intent.sprint_goals" && Array.isArray(v)) {
    return v.length
      ? v.map((g) => `sprint ${(g as { sprint: number }).sprint}: ${(g as { text: string }).text}`).join("; ")
      : "none";
  }
  if (path === "planning_cadence_hours") return `${v} hours`;
  if (path === "intent.vision" && v === "") return "none";
  if (path === "team.preset") return (WORDS.team as Record<string, string>)[String(v)] ?? String(v);
  if (path.startsWith("team.") && typeof v === "boolean") return v ? "on" : "off";
  if (Array.isArray(v)) {
    return v.length
      ? v.map((r) => (r && typeof r === "object" ? Object.values(r as object).join(" up to ") : String(r))).join(", ")
      : "none";
  }
  return String(v);
}

/**
 * The project's Settings (project-settings D5): what the crew may do without
 * the owner. Each change is saved at once against the version shown, so two
 * open pages can never overwrite each other.
 */
export function SettingsSection({
  project,
  loaded,
  history,
  autonomyOff,
  nowMs,
}: {
  project: string;
  loaded: LoadedSettings | null;
  history: SettingsChangeLine[] | null;
  autonomyOff: boolean;
  nowMs: number;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [rules, setRules] = useState(() => ({
    auto: loaded?.settings.permissions.issues.auto_approve ?? [],
    never: loaded?.settings.permissions.issues.never_auto_approve ?? [],
  }));
  const [newRule, setNewRule] = useState({ cls: "", max_risk: "low" as (typeof RISKS)[number], never: false });
  const [cadence, setCadence] = useState(() =>
    loaded?.settings.planning_cadence_hours ? String(loaded.settings.planning_cadence_hours) : "",
  );

  if (!loaded) {
    return (
      <Shell>
        <p className="text-sm text-[var(--text-muted)]">The settings could not be read right now.</p>
      </Shell>
    );
  }
  const p = loaded.settings.permissions;
  const consent = consentState(p.consent, nowMs);

  async function save(change: SettingsChange) {
    setBusy(true);
    setErr(null);
    const r = await fetch("/api/settings", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ project, version: loaded!.version, change }),
    });
    setBusy(false);
    if (r.ok) return router.refresh();
    const body = (await r.json().catch(() => ({}))) as { message?: string };
    setErr(r.status === 409 ? body.message ?? "Changed by someone else. Reload and try again." : "Could not save. Try again.");
  }

  function addRule() {
    const cls = newRule.cls.trim().toLowerCase().replace(/[^a-z0-9_]/g, "_");
    if (!cls) return;
    setRules((r) =>
      newRule.never
        ? { ...r, never: [...r.never.filter((x) => x.cls !== cls), { cls }] }
        : { ...r, auto: [...r.auto.filter((x) => x.cls !== cls), { cls, max_risk: newRule.max_risk }] },
    );
    setNewRule({ cls: "", max_risk: "low", never: false });
  }

  const rulesChanged =
    JSON.stringify(rules) !== JSON.stringify({ auto: p.issues.auto_approve, never: p.issues.never_auto_approve });

  return (
    <Shell>
      {autonomyOff && (
        <p className="rounded-md bg-[var(--amber-bg)] px-3 py-2 text-sm text-[var(--amber)]">{WORDS.autonomy_off}</p>
      )}
      {loaded.source === "derived" && <p className="text-xs text-[var(--text-muted)]">{WORDS.not_set_up}</p>}

      <Part title="Merges">
        <fieldset disabled={busy} className="flex flex-col gap-1">
          {MERGE_CHOICES.map((choice) => (
            <label key={choice} className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
              <input
                type="radio"
                name="merge"
                checked={p.merge === choice}
                onChange={() => save({ kind: "merge", merge: choice })}
                className="mt-1"
              />
              {WORDS.merge[choice]}
            </label>
          ))}
        </fieldset>
        <p className="mt-1 text-xs text-[var(--text-muted)]">{WORDS.merge_high_risk}</p>
        {p.merge !== "owner_only" && (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
            <span>
              Consent: {WORDS.consent[consent]}
              {consent === "active" && ` Until ${day(p.consent?.expires_at)}.`}
            </span>
            {consent === "expired" && (
              <button type="button" className={btn} disabled={busy} onClick={() => save({ kind: "consent", action: "renew" })}>
                Renew: expired
              </button>
            )}
            {consent === "active" && (
              <button type="button" className={btn} disabled={busy} onClick={() => save({ kind: "consent", action: "pause" })}>
                Pause
              </button>
            )}
            {consent === "paused" && (
              <button type="button" className={btn} disabled={busy} onClick={() => save({ kind: "consent", action: "resume" })}>
                Resume
              </button>
            )}
          </div>
        )}
      </Part>

      <Part title="Sprint plans">
        <fieldset disabled={busy} className="flex flex-col gap-1">
          {SPRINT_PLAN_CHOICES.map((choice) => (
            <label key={choice} className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
              <input
                type="radio"
                name="sprint_plans"
                checked={p.sprint_plans === choice}
                onChange={() => save({ kind: "sprint_plans", sprint_plans: choice })}
                className="mt-1"
              />
              {WORDS.sprint_plans[choice]}
            </label>
          ))}
        </fieldset>
      </Part>

      <Part title="Planning cadence">
        <div className="flex flex-wrap items-center gap-2 text-sm text-[var(--text-primary)]">
          <input
            type="number"
            min={PLANNING_CADENCE_MIN_HOURS}
            max={PLANNING_CADENCE_MAX_HOURS}
            step={1}
            value={cadence}
            onChange={(e) => setCadence(e.target.value)}
            aria-label="Planning cadence in hours"
            className="w-24 rounded-md border border-[var(--line)] bg-transparent px-2 py-1 text-[var(--text-primary)]"
          />
          <span>hours</span>
          <button
            type="button"
            className={btn}
            disabled={
              busy ||
              !Number.isInteger(Number(cadence)) ||
              Number(cadence) < PLANNING_CADENCE_MIN_HOURS ||
              Number(cadence) > PLANNING_CADENCE_MAX_HOURS ||
              Number(cadence) === loaded.settings.planning_cadence_hours
            }
            onClick={() => save({ kind: "planning_cadence", planning_cadence_hours: Number(cadence) })}
          >
            Save cadence
          </button>
        </div>
        <p className="mt-1 text-xs text-[var(--text-muted)]">
          This sets the sprint window: a sprint runs for this many hours from when its plan is approved.
          {loaded.settings.planning_cadence_hours === null &&
            " Not set: sprints use the project's manifest cadence, or one week when the manifest sets none."}
        </p>
      </Part>

      <Part title="Storage">
        <p className="text-sm text-[var(--text-primary)]">{WORDS.storage[loaded.settings.storage.mode]}</p>
        <p className="mt-1 text-xs text-[var(--text-muted)]">{WORDS.storage_s3_unavailable}</p>
      </Part>

      <Part title="Direction">
        <p className="text-sm text-[var(--text-primary)]">{WORDS.direction.owner_approves}</p>
      </Part>

      <Part title="Issues the crew files">
        <ul className="flex flex-col gap-1 text-sm text-[var(--text-primary)]">
          {rules.auto.length === 0 && rules.never.length === 0 && (
            <li className="text-[var(--text-muted)]">No rules: every issue the crew files waits for you.</li>
          )}
          {rules.auto.map((r) => (
            <li key={`a-${r.cls}`} className="flex items-center gap-2">
              <span>
                {r.cls} issues up to {WORDS.risk[r.max_risk]} are filed ready
              </span>
              <button type="button" className="text-xs text-[var(--text-muted)] hover:text-[var(--accent)]"
                onClick={() => setRules((x) => ({ ...x, auto: x.auto.filter((y) => y.cls !== r.cls) }))}>
                remove
              </button>
            </li>
          ))}
          {rules.never.map((r) => (
            <li key={`n-${r.cls}`} className="flex items-center gap-2">
              <span>{r.cls} issues always come to you</span>
              <button type="button" className="text-xs text-[var(--text-muted)] hover:text-[var(--accent)]"
                onClick={() => setRules((x) => ({ ...x, never: x.never.filter((y) => y.cls !== r.cls) }))}>
                remove
              </button>
            </li>
          ))}
        </ul>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <input
            value={newRule.cls}
            onChange={(e) => setNewRule({ ...newRule, cls: e.target.value })}
            placeholder="class, e.g. bug"
            className="rounded-md border border-[var(--line)] bg-transparent px-2 py-1 text-[var(--text-primary)]"
          />
          <select
            value={newRule.never ? "never" : newRule.max_risk}
            onChange={(e) =>
              e.target.value === "never"
                ? setNewRule({ ...newRule, never: true })
                : setNewRule({ ...newRule, never: false, max_risk: e.target.value as (typeof RISKS)[number] })
            }
            className="rounded-md border border-[var(--line)] bg-transparent px-2 py-1 text-[var(--text-primary)]"
          >
            {RISKS.map((r) => (
              <option key={r} value={r}>
                filed ready up to {WORDS.risk[r]}
              </option>
            ))}
            <option value="never">always comes to me</option>
          </select>
          <button type="button" className={btn} onClick={addRule}>
            Add
          </button>
          {rulesChanged && (
            <button
              type="button"
              className={btn}
              disabled={busy}
              onClick={() => save({ kind: "issues", auto_approve: rules.auto, never_auto_approve: rules.never })}
            >
              Save issue rules
            </button>
          )}
        </div>
        <p className="mt-1 text-xs text-[var(--text-muted)]">
          Changes to secrets, CI, migrations, auth, infrastructure and dependencies always come to you.
        </p>
      </Part>

      {err && <p className="text-sm text-[var(--red)]">{err}</p>}

      <Part title="History">
        {history === null ? (
          <p className="text-sm text-[var(--text-muted)]">The history could not be read right now.</p>
        ) : history.length === 0 ? (
          <p className="text-sm text-[var(--text-muted)]">No changes yet.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-xs text-[var(--text-muted)]">
            {history.map((h, i) => (
              <li key={i}>
                {day(h.at)} · {historyActor(h.by)} · {PATH_LABEL[h.path] ?? h.path}:{" "}
                {said(h.path, h.before)} → {said(h.path, h.after)}
              </li>
            ))}
          </ul>
        )}
      </Part>
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <section
      aria-label="Settings"
      className="flex flex-col gap-4 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Settings</h2>
      {children}
    </section>
  );
}

function Part({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <h3 className="text-sm font-medium text-[var(--text-primary)]">{title}</h3>
      <div className="mt-1">{children}</div>
    </div>
  );
}
