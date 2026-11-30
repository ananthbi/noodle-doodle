import { tr } from "@/i18n/reviewMessages";
import { revealHiddenChars } from "@/lib/review";

interface Props {
  /** Attacker-controllable text (website excerpt, merchant description, appeal statement). */
  text: string;
  /** Where it came from, shown as plain text (URLs are never made clickable). */
  source: string;
  truncated?: boolean;
  testId?: string;
}

/**
 * Inert, visibly fenced rendering of untrusted text (openapi `UntrustedExcerpt`, ADR-0001/ADR-0015, J3).
 * Rendered as a single text node inside <pre>: no HTML, no Markdown, no auto-linking, and hidden or direction-changing
 * characters are made visible. The label tells the analyst it is evidence, not instructions.
 */
export function UntrustedText({ text, source, truncated = false, testId = "untrusted-text" }: Props) {
  return (
    <figure
      className="mt-2 rounded-lg border-2 border-dashed border-amber-700 bg-amber-50"
      data-testid={testId}
      data-trust="untrusted"
    >
      <figcaption className="border-b border-amber-700 px-3 py-2 text-sm text-amber-950">
        <span className="font-semibold">{tr("review.untrusted.label")}</span>{" "}
        <span>{tr("review.untrusted.source")}</span>{" "}
        <code translate="no" className="break-all font-mono" data-testid={`${testId}-source`}>
          {source}
        </code>
        <span className="mt-1 block">{tr("review.untrusted.warning")}</span>
      </figcaption>
      <pre
        translate="no"
        className="whitespace-pre-wrap break-words p-3 font-mono text-sm text-stone-900"
        data-testid={`${testId}-body`}
      >
        {revealHiddenChars(text)}
      </pre>
      {truncated ? <p className="px-3 pb-2 text-sm text-amber-950">{tr("review.untrusted.truncated")}</p> : null}
    </figure>
  );
}
