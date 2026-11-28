"use client";

import { forwardRef } from "react";
import type { CheckView } from "@/api/types";
import { t, tDynamic } from "@/i18n/messages";
import { safeExternalUrl } from "@/lib/safeUrl";
import { card, heading, primaryButton } from "./ui";

interface Props {
  requiredChecks: readonly string[];
  checks: Readonly<Record<string, CheckView>>;
}

const STATUS_STYLE: Record<CheckView["status"], string> = {
  pending: "bg-stone-100 text-stone-800 ring-stone-400",
  action_required: "bg-amber-50 text-amber-900 ring-amber-700",
  pass: "bg-emerald-50 text-emerald-900 ring-emerald-700",
  warn: "bg-emerald-50 text-emerald-900 ring-emerald-700",
  review: "bg-sky-50 text-sky-900 ring-sky-700",
  fail: "bg-sky-50 text-sky-900 ring-sky-700",
  needs_document: "bg-amber-50 text-amber-900 ring-amber-700",
  error: "bg-sky-50 text-sky-900 ring-sky-700",
};

/**
 * Merchant-facing check progress. Status is always conveyed as text (not colour alone). Failed or errored checks
 * are shown as "being reviewed": merchants never see scores, reason codes or vendor detail.
 */
export const ChecksList = forwardRef<HTMLHeadingElement, Props>(function ChecksList(
  { requiredChecks, checks },
  headingRef,
) {
  const names = [...requiredChecks, ...Object.keys(checks).filter((name) => !requiredChecks.includes(name))];

  return (
    <section aria-labelledby="checks-heading" className={card} data-testid="checks-step">
      <h2 id="checks-heading" ref={headingRef} tabIndex={-1} className={heading} data-testid="checks-heading">
        {t("checks.heading")}
      </h2>
      <p className="mt-1 text-sm text-stone-700">{t("checks.intro")}</p>
      <ul className="mt-4 space-y-3" data-testid="checks-list">
        {names.map((name) => {
          const check = checks[name] ?? { check: name, status: "pending" as const };
          const actionUrl = check.status === "action_required" ? safeExternalUrl(check.action_url) : null;
          return (
            <li key={name} data-testid={`check-${name}`} data-status={check.status} className="flex flex-col gap-2">
              <div className="flex items-center justify-between gap-3">
                <span className="font-medium text-stone-900">{tDynamic(`checks.name.${name}`, "checks.name.other")}</span>
                <span
                  className={`rounded-full px-2.5 py-0.5 text-sm font-medium ring-1 ${STATUS_STYLE[check.status]}`}
                  data-testid={`check-status-${name}`}
                >
                  {tDynamic(`checks.status.${check.status}`, "checks.status.pending")}
                </span>
              </div>
              {actionUrl ? (
                <div>
                  <a
                    href={actionUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    referrerPolicy="no-referrer"
                    className={primaryButton}
                    aria-describedby={`check-action-hint-${name}`}
                    data-testid={`check-action-${name}`}
                  >
                    {t("checks.action")}
                  </a>
                  <p id={`check-action-hint-${name}`} className="mt-1 text-sm text-stone-700">
                    {t("checks.actionHint")}
                  </p>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
});
