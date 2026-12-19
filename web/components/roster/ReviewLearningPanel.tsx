import type { SeatLearning } from "@/lib/review-learning";

/**
 * engineer-learning D3: what an engineer's reviews keep raising, the lines
 * its prompt carries now, and whether the theme came up less once it did.
 * `seats` is null when the reviews could not be read.
 */
export function ReviewLearningPanel({ seats }: { seats: SeatLearning[] | null }) {
  return (
    <section aria-labelledby="review-learning" className="mt-6">
      <h2 id="review-learning" className="text-sm font-semibold">
        Learning from reviews
      </h2>
      {seats === null ? (
        <p className="mt-2 text-sm text-[var(--text-muted)]">The review records could not be read.</p>
      ) : seats.length === 0 ? (
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          No crew review of this engineer&apos;s PRs is recorded yet.
        </p>
      ) : (
        <div className="mt-2 space-y-4">
          {seats.map((s) => (
            <div key={s.seat} className="rounded-lg border border-[var(--line)] px-3 py-2 text-sm">
              <div className="text-xs text-[var(--text-muted)]">
                {s.seat} · {s.reviewedPrs} reviewed PR{s.reviewedPrs === 1 ? "" : "s"}
              </div>
              <h3 className="mt-2 text-xs font-medium">In the prompt now</h3>
              {s.guidance.length === 0 ? (
                <p className="text-xs text-[var(--text-muted)]">
                  Nothing: no theme came up on two of the last five reviewed PRs.
                </p>
              ) : (
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">
                  {s.guidance.map((g) => (
                    <li key={g.theme}>
                      {g.line}{" "}
                      <span className="text-[var(--text-muted)]">
                        (raised on {g.prs} of the last {g.window})
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {s.effects.length > 0 && (
                <>
                  <h3 className="mt-2 text-xs font-medium">Before and since each line</h3>
                  <table className="mt-1 w-full text-xs">
                    <thead className="text-left text-[var(--text-muted)]">
                      <tr>
                        <th className="font-normal">Theme</th>
                        <th className="font-normal">Before the line</th>
                        <th className="font-normal">Since</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.effects.map((e) => (
                        <tr key={e.theme} title={e.line}>
                          <td>{e.theme.replaceAll("_", " ")}</td>
                          <td>
                            {e.before} of {e.beforePrs} PRs
                          </td>
                          <td>
                            {e.sincePrs === 0 ? "no PRs reviewed since" : `${e.since} of ${e.sincePrs} PRs`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
