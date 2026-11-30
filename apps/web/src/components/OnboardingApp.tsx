"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CaseStatus, ProfileEdits } from "@/api/types";
import { t } from "@/i18n/messages";
import { advanceStatus } from "@/lib/caseReducer";
import { AppealPanel } from "./AppealPanel";
import { ChatPanel } from "./ChatPanel";
import { ChecksList } from "./ChecksList";
import { ClaimStep } from "./ClaimStep";
import { DecisionPanel, LiveBanner, PaymentStep, StatusNotice } from "./OutcomePanels";
import { ProfileCard } from "./ProfileCard";
import { StartForm } from "./StartForm";
import { card, heading, primaryButton } from "./ui";
import { useOnboarding, type ConfirmResult } from "./useOnboarding";

interface Props {
  apiBaseUrl: string;
  initialCaseId: string | null;
}

/** True when `status` has reached `target` in the case lifecycle. */
function reached(status: CaseStatus | null, target: CaseStatus): boolean {
  return status !== null && advanceStatus(target, status) === status;
}

type FocusTarget = "chat" | "checks" | null;

const POST_CONFIRMATION: ReadonlySet<CaseStatus> = new Set<CaseStatus>([
  "verifying",
  "in_review",
  "awaiting_payment",
  "live",
]);

export function OnboardingApp({ apiBaseUrl, initialCaseId }: Props) {
  const onboarding = useOnboarding(apiBaseUrl, initialCaseId);
  const { phase, state, connection, announcement } = onboarding;
  const chatHeadingRef = useRef<HTMLHeadingElement>(null);
  const checksHeadingRef = useRef<HTMLHeadingElement>(null);
  const [focusTarget, setFocusTarget] = useState<FocusTarget>(null);

  const status = state.status;
  const confirmed =
    state.profileConfirmedAt !== null ||
    (status !== null && POST_CONFIRMATION.has(status));

  // Move focus only in response to the merchant's own actions (start, confirm), never on background events.
  // Re-runs when the target section may have just rendered.
  useEffect(() => {
    if (!focusTarget) return;
    const target = focusTarget === "chat" ? chatHeadingRef.current : checksHeadingRef.current;
    if (target) {
      target.focus();
      setFocusTarget(null);
    }
  }, [focusTarget, phase, confirmed]);

  const handleStart = useCallback(
    async (description: string, url: string | null) => {
      const ok = await onboarding.start(description, url);
      if (ok) setFocusTarget("chat");
      return ok;
    },
    [onboarding],
  );

  const handleConfirm = useCallback(
    async (edits?: ProfileEdits): Promise<ConfirmResult> => {
      const result = await onboarding.confirm(edits);
      if (result === "ok") setFocusTarget("checks");
      return result;
    },
    [onboarding],
  );

  return (
    <div className="space-y-6" data-testid="onboarding" data-phase={phase} data-case-status={status ?? "none"}>
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only" data-testid="announcer">
        {announcement}
      </div>

      {connection === "reconnecting" || connection === "stopped" ? (
        <p
          role="status"
          className="rounded-lg border border-amber-700 bg-amber-50 px-4 py-2 text-amber-950"
          data-testid="connection-status"
          data-state={connection}
        >
          {connection === "reconnecting" ? t("connection.reconnecting") : t("connection.offline")}
        </p>
      ) : null}

      {phase === "start" ? <StartForm onStart={handleStart} /> : null}

      {phase === "loading" ? (
        <p role="status" className="text-stone-800" data-testid="resume-loading">
          {t("resume.loading")}
        </p>
      ) : null}

      {phase === "missingSession" ? (
        <section aria-labelledby="resume-heading" className={card} data-testid="resume-missing">
          <h2 id="resume-heading" className={heading}>
            {t("resume.missingHeading")}
          </h2>
          <p className="mt-2 text-stone-900">{t("resume.missingBody")}</p>
          <Link href="/" className={`${primaryButton} mt-4`} data-testid="start-over">
            {t("resume.startOver")}
          </Link>
        </section>
      ) : null}

      {phase === "loadError" ? (
        <section className={card} data-testid="resume-error">
          <p role="alert" className="text-stone-900">
            {t("resume.error")}
          </p>
          <button type="button" className={`${primaryButton} mt-3`} onClick={onboarding.reload} data-testid="resume-retry">
            {t("resume.retry")}
          </button>
        </section>
      ) : null}

      {phase === "ready" ? (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
          <ChatPanel
            ref={chatHeadingRef}
            messages={state.messages}
            awaitingAgent={state.awaitingAgent}
            canReply={status === "intake" || status === "awaiting_confirmation" || status === null}
            onSend={onboarding.sendMessage}
            onRetry={onboarding.retryMessage}
          />
          <div className="space-y-6">
            {status === "live" ? <LiveBanner ttftSeconds={state.ttftSeconds} /> : null}
            {state.profile ? (
              <ProfileCard
                profile={state.profile}
                confirmed={confirmed}
                canConfirm={status === "awaiting_confirmation"}
                onConfirm={handleConfirm}
              />
            ) : null}
            {reached(status, "awaiting_confirmation") ? (
              <ClaimStep claimed={state.claimed} onClaim={onboarding.claim} />
            ) : null}
            {confirmed ? (
              <ChecksList ref={checksHeadingRef} requiredChecks={state.requiredChecks} checks={state.checks} />
            ) : null}
            {state.decision ? <DecisionPanel decision={state.decision} hasAppeal={state.appeal !== null} /> : null}
            {state.appeal ? (
              <AppealPanel appeal={state.appeal} claimed={state.claimed} onSubmit={onboarding.submitAppeal} />
            ) : null}
            {status === "awaiting_payment" || status === "live" || state.payment || state.integration ? (
              <PaymentStep status={status} integration={state.integration} payment={state.payment} />
            ) : null}
            {status === "in_review" || status === "declined" || status === "waitlisted" ? (
              <StatusNotice
                status={status}
                waitlistMessage={state.waitlistMessage}
                claimed={state.claimed}
                hasAppeal={state.appeal !== null}
              />
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
