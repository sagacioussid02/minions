"use client";

import { useState, useTransition } from "react";
import { useRouter } from "next/navigation";
import { OnboardShell } from "./OnboardShell";
import type { GhRepo } from "@/lib/github-app";
import type { OnboardingStep } from "@/lib/onboarding";

const btnPrimary =
  "rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50";
const link = "text-sm font-medium text-[var(--accent)] hover:underline";

export function StepRepos({
  installUrl,
  repos,
  cap,
  selected,
  furthest = "repos",
}: {
  installUrl: string | null;
  repos: GhRepo[] | null | "unavailable";
  cap: number;
  selected: string[];
  furthest?: OnboardingStep;
}) {
  const router = useRouter();
  const [picked, setPicked] = useState<Set<string>>(new Set(selected));
  const [retrying, startRetry] = useTransition();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!installUrl) {
    return (
      <OnboardShell step="repos" furthest={furthest} title="Connect your repositories">
        <p className="text-sm leading-relaxed text-[var(--text-muted)]">
          The minions GitHub App isn&apos;t configured for this deployment
          yet, so repositories can&apos;t be connected. This is a one-time
          setup the workspace operator (founder) does at{" "}
          <code>/admin/github-app</code> — if you&apos;re a beta user, ask
          your operator to finish that step, then reload this page. (Local
          developers can instead set <code>MINIONS_GITHUB_APP_*</code> in{" "}
          <code>web/.env.local</code>.)
        </p>
      </OnboardShell>
    );
  }

  if (repos === null) {
    return (
      <OnboardShell step="repos" furthest={furthest} title="Connect your repositories">
        <p className="mb-6 text-sm leading-relaxed text-[var(--text-muted)]">
          Install the minions GitHub App and choose the repositories it may work
          on. You can change this anytime from GitHub.
        </p>
        <a href={installUrl} className={btnPrimary}>
          Install the GitHub App →
        </a>
      </OnboardShell>
    );
  }

  if (repos === "unavailable") {
    return (
      <OnboardShell step="repos" furthest={furthest} title="Choose repositories">
        <p role="alert" className="mb-6 text-sm leading-relaxed text-[var(--text-muted)]">
          We couldn&apos;t load your repositories from GitHub. Try again before
          changing your GitHub App settings.
        </p>
        <button
          type="button"
          onClick={() => startRetry(() => router.refresh())}
          disabled={retrying}
          className={btnPrimary}
        >
          {retrying ? "Retrying…" : "Try again"}
        </button>
      </OnboardShell>
    );
  }

  // Keep the remembered selection across a refresh, but only count and save
  // repositories that the installation currently lists.
  const getAvailablePicked = (selection: Set<string>) =>
    repos.filter((repo) => selection.has(repo.full_name));
  const availablePicked = getAvailablePicked(picked);

  function toggle(fullName: string) {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(fullName)) next.delete(fullName);
      else if (getAvailablePicked(prev).length < cap) next.add(fullName);
      return next;
    });
  }

  async function cont() {
    setBusy(true);
    setError(null);
    try {
      const chosen = availablePicked.map((r) => ({ full_name: r.full_name, default_branch: r.default_branch }));
      const res = await fetch("/api/onboard/repos", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ repos: chosen }),
      });
      if (res.ok) {
        // Back to the furthest step, also when this one was opened from the step bar.
        router.push("/onboard");
        router.refresh();
        return;
      }
      const j = await res.json().catch(() => ({}));
      setError(
        j.error === "project_cap_reached"
          ? `Project cap reached (${j.cap}). Pick fewer repositories.`
          : "Could not save your repositories — try again.",
      );
    } catch {
      setError("Could not reach the server — check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <OnboardShell step="repos" furthest={furthest} title="Choose repositories">
      <p className="mb-4 text-sm text-[var(--text-muted)]">
        Pick up to {cap}. ({availablePicked.length}/{cap} selected)
      </p>
      {repos.length === 0 ? (
        <p className="mb-6 text-sm text-[var(--text-muted)]">
          No repositories in this installation.{" "}
          <a href={installUrl} className={link}>
            Add some on GitHub →
          </a>
        </p>
      ) : (
        <div className="mb-6 max-h-72 space-y-1 overflow-y-auto">
          {repos.map((r) => {
            const checked = picked.has(r.full_name);
            const disabled = !checked && availablePicked.length >= cap;
            return (
              <label
                key={r.id}
                className={`flex items-center gap-3 rounded-md border px-3 py-2 text-sm ${
                  checked
                    ? "border-[var(--accent)] bg-[var(--accent)]/10"
                    : "border-[var(--line)]"
                } ${disabled ? "opacity-40" : "cursor-pointer"}`}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={disabled}
                  onChange={() => toggle(r.full_name)}
                />
                <span className="text-[var(--text-primary)]">{r.full_name}</span>
                {r.private && (
                  <span className="ml-auto text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                    private
                  </span>
                )}
              </label>
            );
          })}
        </div>
      )}
      {error && <p className="mb-3 text-sm text-[var(--state-danger)]">{error}</p>}
      <div className="flex items-center justify-between">
        <a href={installUrl} className={link}>
          Manage on GitHub
        </a>
        <button
          type="button"
          onClick={cont}
          disabled={busy || availablePicked.length === 0}
          className={btnPrimary}
        >
          Continue
        </button>
      </div>
    </OnboardShell>
  );
}
