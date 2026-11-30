"use client";

import { useState } from "react";
import type { CaseStatus, IntegrationRecommendation, PaymentView } from "@/api/types";
import { t, type MessageKey } from "@/i18n/messages";
import type { DecisionState } from "@/lib/caseReducer";
import { formatDuration, formatMoney } from "@/lib/format";
import { safeExternalUrl } from "@/lib/safeUrl";
import { card, heading, primaryButton } from "./ui";

/** Plain-language explanations for well-known condition codes; the binding terms are the template text itself. */
const CONDITION_HELP: Readonly<Record<string, MessageKey>> = {
  rolling_reserve: "decision.conditionHelp.rolling_reserve",
  payout_hold: "decision.conditionHelp.payout_hold",
};

/**
 * Decision copy is template-rendered by the backend (FR-1.7); it is shown as plain text. `hasAppeal` hides the
 * generic "ask for a review" line when the appeal panel below already offers exactly that.
 */
export function DecisionPanel({ decision, hasAppeal = false }: { decision: DecisionState; hasAppeal?: boolean }) {
  return (
    <section aria-labelledby="decision-heading" className={card} data-testid="decision" data-tier={decision.tier}>
      <h2 id="decision-heading" className={heading}>
        {t("decision.heading")}
      </h2>
      <p className="mt-2 whitespace-pre-wrap text-stone-900" data-testid="decision-message">
        {decision.message}
      </p>
      {decision.monthlyLimit ? (
        <p className="mt-2 text-stone-900" data-testid="decision-limit">
          {t("decision.limit", { amount: formatMoney(decision.monthlyLimit) })}
        </p>
      ) : null}
      {decision.conditions.length > 0 ? (
        <>
          <h3 className="mt-3 font-medium text-stone-900">{t("decision.conditions")}</h3>
          <p className="mt-1 text-sm text-stone-700" data-testid="decision-conditions-intro">
            {t("decision.conditionsIntro")}
          </p>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-stone-900" data-testid="decision-conditions">
            {decision.conditions.map((condition) => {
              const help = CONDITION_HELP[condition.code];
              return (
                <li key={condition.code} data-testid="decision-condition" data-code={condition.code}>
                  <span className="whitespace-pre-wrap">{condition.text}</span>
                  {help ? (
                    <span className="mt-0.5 block text-sm text-stone-700" data-testid="decision-condition-help">
                      {t(help)}
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </>
      ) : null}
      {hasAppeal ? null : <p className="mt-3 text-sm text-stone-700">{t("decision.humanReview")}</p>}
    </section>
  );
}

interface PaymentProps {
  status: CaseStatus | null;
  integration: IntegrationRecommendation | null;
  payment: PaymentView | null;
}

export function PaymentStep({ status, integration, payment }: PaymentProps) {
  const [opened, setOpened] = useState(false);
  const approveUrl = payment?.status === "link_created" ? safeExternalUrl(payment.approve_url) : null;

  return (
    <section aria-labelledby="payment-heading" className={card} data-testid="payment-step">
      <h2 id="payment-heading" className={heading}>
        {t("payment.heading")}
      </h2>
      {integration ? (
        <div className="mt-3" data-testid="integration-primary" data-integration-id={integration.primary.id}>
          <p className="text-sm font-medium uppercase tracking-wide text-emerald-900">{t("payment.recommended")}</p>
          <h3 className="mt-1 text-base font-semibold text-stone-900">{integration.primary.name}</h3>
          <p className="mt-1 text-stone-900">{integration.primary.description}</p>
          <p className="mt-1 text-sm text-stone-700">
            {t("payment.effort", { effort: integration.primary.effort })} ·{" "}
            {t("payment.timeToLive", { time: integration.primary.time_to_live })}
          </p>
          {integration.alternatives.length > 0 ? (
            <details className="mt-2">
              <summary className="cursor-pointer text-sm font-medium text-emerald-900 underline">
                {t("payment.alternatives")}
              </summary>
              <ul className="mt-2 space-y-1 text-sm text-stone-900" data-testid="integration-alternatives">
                {integration.alternatives.map((option) => (
                  <li key={option.id}>
                    <span className="font-medium">{option.name}</span>: {option.description}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </div>
      ) : null}

      <div className="mt-4">
        {payment?.status === "completed" ? (
          <p className="font-medium text-emerald-900" data-testid="payment-received">
            {t("payment.received", { amount: formatMoney(payment.amount) })}
          </p>
        ) : approveUrl && payment ? (
          <>
            <p className="text-stone-900">{t("payment.testIntro", { amount: formatMoney(payment.amount) })}</p>
            <a
              href={approveUrl}
              target="_blank"
              rel="noopener noreferrer"
              referrerPolicy="no-referrer"
              onClick={() => setOpened(true)}
              className={`${primaryButton} mt-3`}
              data-testid="send-test-payment"
            >
              {t("payment.sendTest")} <span className="sr-only">{t("payment.opensNewTab")}</span>
            </a>
            <p role="status" className="mt-2 min-h-6 text-sm text-stone-700" data-testid="payment-waiting">
              {opened ? t("payment.waiting") : ""}
            </p>
          </>
        ) : status === "awaiting_payment" ? (
          <p role="status" className="text-sm text-stone-700" data-testid="payment-preparing">
            {t("payment.preparing")}
          </p>
        ) : null}
      </div>
    </section>
  );
}

export function LiveBanner({ ttftSeconds }: { ttftSeconds: number | null }) {
  return (
    <section
      aria-labelledby="live-heading"
      className="rounded-xl border border-emerald-800 bg-emerald-50 p-5"
      data-testid="live-banner"
    >
      <h2 id="live-heading" className="text-xl font-semibold text-emerald-950">
        {t("live.heading")}
      </h2>
      <p className="mt-1 text-stone-900">{t("live.body")}</p>
      {ttftSeconds !== null ? (
        <p className="mt-2 font-medium text-stone-900" data-testid="ttft" data-ttft-seconds={ttftSeconds}>
          {t("live.ttft", { duration: formatDuration(ttftSeconds) })}
        </p>
      ) : null}
    </section>
  );
}

interface StatusNoticeProps {
  status: CaseStatus;
  waitlistMessage: string | null;
  claimed?: boolean;
  hasAppeal?: boolean;
}

/**
 * Plain-language status for states where the merchant waits (review), can't continue (decline) or is waitlisted (J5).
 * Each says what happens next and whether they need to do anything.
 */
export function StatusNotice({ status, waitlistMessage, claimed = false, hasAppeal = false }: StatusNoticeProps) {
  const text =
    status === "in_review"
      ? t("status.in_review")
      : status === "declined"
        ? t("status.declined")
        : status === "waitlisted"
          ? (waitlistMessage ?? t("status.waitlisted"))
          : null;
  if (!text) return null;
  const next =
    status === "in_review"
      ? t("status.in_review.next")
      : status === "declined"
        ? hasAppeal
          ? t("status.declined.appeal")
          : t("status.declined.next")
        : status === "waitlisted"
          ? claimed
            ? t("status.waitlisted.nextClaimed")
            : t("status.waitlisted.next")
          : null;
  return (
    <section className={card} data-testid={`status-${status}`} aria-labelledby={`status-${status}-heading`}>
      <h2 id={`status-${status}-heading`} className={heading}>
        {status === "in_review"
          ? t("status.in_review.heading")
          : status === "declined"
            ? t("status.declined.heading")
            : t("status.waitlisted.heading")}
      </h2>
      <p className="mt-2 whitespace-pre-wrap text-stone-900" data-testid={`status-${status}-message`}>
        {text}
      </p>
      {next ? (
        <p className="mt-2 text-sm text-stone-700" data-testid={`status-${status}-next`}>
          {next}
        </p>
      ) : null}
    </section>
  );
}
