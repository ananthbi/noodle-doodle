"use client";

import { forwardRef } from "react";
import type { ApiError } from "@/api/client";
import { tr } from "@/i18n/reviewMessages";
import { problemMessageKey } from "@/lib/review";

interface Props {
  error: ApiError;
  testId?: string;
}

/**
 * An API problem shown to an analyst: plain-language copy keyed on the stable problem `code` (never `title`), the
 * code itself (so QA and support can match it), field errors as plain text, and the trace id for support.
 * Focusable so forms can move focus here after a failed submit.
 */
export const ProblemAlert = forwardRef<HTMLDivElement, Props>(function ProblemAlert(
  { error, testId = "review-problem" },
  ref,
) {
  return (
    <div
      ref={ref}
      tabIndex={-1}
      role="alert"
      className="rounded-lg border-2 border-red-700 bg-red-50 p-3 text-red-900 focus:outline focus:outline-2 focus:outline-offset-2 focus:outline-red-900"
      data-testid={testId}
      data-problem-code={error.code}
    >
      <p className="font-semibold">{tr(problemMessageKey(error.code))}</p>
      <p className="mt-1 text-sm">
        {tr("review.problem.code")} <code className="font-mono">{error.code}</code>
        {error.traceId ? (
          <>
            {" · "}
            {tr("review.problem.trace")} <code className="font-mono">{error.traceId}</code>
          </>
        ) : null}
      </p>
      {error.errors.length > 0 ? (
        <ul className="mt-2 list-disc pl-5 text-sm" data-testid={`${testId}-errors`}>
          {error.errors.map((fieldError, index) => (
            <li key={`${fieldError.pointer}-${index}`}>
              <code className="font-mono">{fieldError.pointer}</code>: {fieldError.detail}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
});
