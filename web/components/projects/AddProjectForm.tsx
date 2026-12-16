"use client";

import { useState } from "react";
import Link from "next/link";
import type { GhRepo } from "@/lib/github-app";

const labelCls = "mb-1 block text-xs uppercase tracking-wider text-[var(--text-muted)]";
const inputCls =
  "w-full rounded-md border border-[var(--line)] bg-[var(--bg-surface)] px-3 py-2 text-sm text-[var(--text-primary)]";
const btnPrimary =
  "rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50";
const link = "text-sm font-medium text-[var(--accent)] hover:underline";

type ErrorState = { message: string; installUrl?: string } | null;

/**
 * Add-project form (#390): pick ONE repository from the tenant's GitHub
 * App installation, name the project, optionally give the crew a launch
 * brief. The server re-verifies the repo against the installation before
 * creating anything — this list is a convenience, not the check.
 */
export function AddProjectForm({
  repos,
  connected,
  installUrl,
}: {
  repos: GhRepo[];
  connected: string[];
  installUrl: string;
}) {
  const connectedSet = new Set(connected);
  const available = repos.filter((r) => !connectedSet.has(r.full_name));
  const [picked, setPicked] = useState<string>("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [goal, setGoal] = useState("");
  const [pocMeans, setPocMeans] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorState>(null);
  const [done, setDone] = useState<string | null>(null);

  function pick(fullName: string) {
    setPicked(fullName);
    const repo = repos.find((r) => r.full_name === fullName);
    if (repo) setName(repo.name);
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/projects/add", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          repoFullName: picked,
          name,
          description,
          goal,
          pocMeans,
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        ok?: boolean;
        project?: string;
        error?: string;
        installUrl?: string;
        warning?: string;
      };
      if (res.ok && data.ok) {
        setDone(data.warning ?? null);
        return;
      }
      if (data.error === "repo_not_in_installation") {
        setError({
          message:
            "That repository isn't in your GitHub App installation, so it can't be connected. Add it to the installation first:",
          installUrl: data.installUrl ?? installUrl,
        });
      } else if (data.error === "already_connected") {
        setError({ message: "That repository is already connected as a project." });
      } else if (data.error === "project_cap_reached") {
        setError({ message: "Your plan's project limit is reached." });
      } else if (data.error === "app_not_installed") {
        setError({
          message: "The GitHub App isn't installed for your account yet:",
          installUrl: data.installUrl ?? installUrl,
        });
      } else {
        setError({
          message: "Something went wrong connecting that project. Please try again.",
        });
      }
    } catch {
      setError({
        message: "Something went wrong connecting that project. Please try again.",
      });
    } finally {
      setBusy(false);
    }
  }

  if (done !== null) {
    return (
      <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-5">
        <p className="text-sm font-medium text-[var(--text-primary)]">
          {name || picked} is connected — your crew is planning its first
          sprint.
        </p>
        {done && (
          <p className="mt-2 text-sm text-[var(--text-muted)]">{done}</p>
        )}
        <div className="mt-4 flex gap-4">
          <Link href="/hq/sprint" className={link}>
            Go to the sprint board →
          </Link>
          <Link href="/hq" className={link}>
            Back to Home
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      <div>
        <span className={labelCls}>Repository</span>
        {repos.length === 0 ? (
          <p className="text-sm text-[var(--text-muted)]">
            Your GitHub App installation doesn&apos;t have access to any
            repositories yet.{" "}
            <a href={installUrl} className={link}>
              Manage the installation →
            </a>
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {repos.map((r) => {
              const isConnected = connectedSet.has(r.full_name);
              const isPicked = picked === r.full_name;
              return (
                <li key={r.id}>
                  <button
                    type="button"
                    disabled={isConnected}
                    onClick={() => pick(r.full_name)}
                    className={`flex w-full items-center justify-between rounded-md border px-3 py-2 text-left text-sm transition ${
                      isPicked
                        ? "border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--text-primary)]"
                        : "border-[var(--line)] bg-[var(--bg-surface)] text-[var(--text-primary)] hover:bg-[var(--bg-elevated)]/40"
                    } ${isConnected ? "cursor-not-allowed opacity-50" : ""}`}
                  >
                    <span className="font-mono">{r.full_name}</span>
                    <span className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                      {r.private ? "private" : "public"}
                      {isConnected && (
                        <span className="rounded bg-[var(--bg-elevated)] px-2 py-0.5">
                          Already connected
                        </span>
                      )}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        {repos.length > 0 && available.length > 0 && (
          <p className="mt-2 text-xs text-[var(--text-muted)]">
            Don&apos;t see your repo?{" "}
            <a href={installUrl} className={link}>
              Add it to the GitHub App installation →
            </a>
          </p>
        )}
      </div>

      {picked && (
        <>
          <div>
            <label className={labelCls} htmlFor="ap-name">
              Project name
            </label>
            <input
              id="ap-name"
              className={inputCls}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label className={labelCls} htmlFor="ap-desc">
              One-line description
            </label>
            <input
              id="ap-desc"
              className={inputCls}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <div>
            <label className={labelCls} htmlFor="ap-goal">
              What should it do? (optional)
            </label>
            <input
              id="ap-goal"
              className={inputCls}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
            />
          </div>
          <div>
            <label className={labelCls} htmlFor="ap-poc">
              What would you show someone to call it a POC? (optional)
            </label>
            <input
              id="ap-poc"
              className={inputCls}
              value={pocMeans}
              onChange={(e) => setPocMeans(e.target.value)}
            />
          </div>
        </>
      )}

      {error && (
        <p className="text-sm text-[var(--text-primary)]">
          {error.message}{" "}
          {error.installUrl && (
            <a href={error.installUrl} className={link}>
              Manage the installation →
            </a>
          )}
        </p>
      )}

      <div>
        <button
          type="button"
          className={btnPrimary}
          disabled={!picked || busy}
          onClick={submit}
        >
          {busy ? "Connecting…" : "Connect project"}
        </button>
      </div>
    </div>
  );
}
