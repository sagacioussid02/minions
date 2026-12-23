import { previewText } from "@/lib/expandable";

/**
 * Inline text that expands in place when it exceeds `max` characters.
 * Short text renders as-is; long text renders its preview as a <details>
 * summary, with the full text one click/tap away (#246 — sprint card
 * summaries and goals previously truncated with no way to expand).
 */
export function ExpandableText({
  text,
  max,
  className,
}: {
  text: string;
  max: number;
  className?: string;
}) {
  const { truncated, preview } = previewText(text, max);
  if (!truncated) return <span className={className}>{text}</span>;
  return (
    <details className={className}>
      <summary className="cursor-pointer" title={text}>
        {preview}{" "}
        <span className="whitespace-nowrap text-[var(--accent)]">show more</span>
      </summary>
      <span className="whitespace-pre-wrap break-words">{text}</span>
    </details>
  );
}
