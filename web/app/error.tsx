"use client";

/**
 * Shown when a page fails on the server, most often because the database is
 * unreachable. Without it Next.js shows a bare "Application error" page.
 */
export default function ErrorPage({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="mx-auto flex max-w-md flex-col gap-3 px-6 py-24 text-center">
      <h1 className="text-xl font-semibold">We couldn&apos;t load your crew</h1>
      <p className="text-[var(--text-muted)]">
        Something on our side failed, often the database being unreachable. Your work and
        settings are not affected.
      </p>
      <button
        type="button"
        onClick={reset}
        className="mx-auto rounded-md border border-[var(--line)] px-4 py-2 hover:border-[var(--accent)]/40"
      >
        Try again
      </button>
      {error.digest && (
        <p className="font-mono text-xs text-[var(--text-muted)]">Reference {error.digest}</p>
      )}
    </main>
  );
}
