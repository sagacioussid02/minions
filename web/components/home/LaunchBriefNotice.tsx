import Link from "next/link";

export function LaunchBriefNotice({ projects }: { projects: readonly string[] }) {
  if (projects.length === 0) return null;
  return (
    <p className="text-sm">
      First sprint planning needs a launch brief for {projects.join(", ")}.{" "}
      <Link className="underline" href="/hq#launch-setup">Add a launch brief</Link>.
    </p>
  );
}
