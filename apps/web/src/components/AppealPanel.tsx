"use client";

import { useRef, useState, type FormEvent } from "react";
import { newIdempotencyKey } from "@/api/client";
import type { AppealView } from "@/api/types";
import { t, type MessageKey } from "@/i18n/messages";
import { formatDate } from "@/lib/format";
import type { AppealResult } from "./useOnboarding";
import { card, errorText, heading, hint, input, label, primaryButton, secondaryButton } from "./ui";

export const APPEAL_STATEMENT_MAX = 4000;

interface Props {
  appeal: AppealView;
  claimed: boolean;
  onSubmit(statement: string, idempotencyKey: string): Promise<AppealResult>;
}

const ERROR_KEYS: Record<Exclude<AppealResult, "ok">, MessageKey> = {
  claim_required: "appeal.errorClaim",
  closed: "appeal.errorClosed",
  limit: "appeal.errorLimit",
  unavailable: "appeal.errorUnavailable",
  invalid: "appeal.errorInvalid",
  error: "appeal.error",
};

/** Move focus to the claim step's email field (the merchant must save progress before adding details). */
function focusClaim(): void {
  const field = document.getElementById("claim-email");
  if (field) {
    field.scrollIntoView({ block: "center" });
    field.focus();
  }
}

/**
 * Appeal of an automated decline (ADR-0001 D6, J9). Copy comes from pack templates (`appeal.message`). The statement
 * may contain personal data: it is read from an uncontrolled field at submit time and goes straight to the API. It
 * never enters React state, the case reducer, logs or announcements, and the field is cleared after it is accepted.
 */
export function AppealPanel({ appeal, claimed, onSubmit }: Props) {
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  /** The key is reused only while the same text is retried (the API rejects a reused key with a new body). */
  const pending = useRef<{ key: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Exclude<AppealResult, "ok"> | "empty" | null>(null);
  const [sent, setSent] = useState(false);

  const open = appeal.status === "open";
  const atLimit = appeal.statements_submitted >= appeal.max_statements;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const field = fieldRef.current;
    if (!field || busy) return;
    const text = field.value.trim();
    if (text === "") {
      setError("empty");
      field.focus();
      return;
    }
    if (!pending.current || pending.current.text !== text) {
      pending.current = { key: newIdempotencyKey(), text };
    }
    setBusy(true);
    setError(null);
    setSent(false);
    const result = await onSubmit(text, pending.current.key);
    setBusy(false);
    if (result === "ok") {
      pending.current = null;
      formRef.current?.reset();
      setSent(true);
      return;
    }
    setError(result);
    if (result === "claim_required") {
      focusClaim();
    } else {
      field.focus();
    }
  }

  return (
    <section
      aria-labelledby="appeal-heading"
      className={card}
      data-testid="appeal-panel"
      data-appeal-status={appeal.status}
      data-outcome={appeal.outcome ?? "none"}
    >
      <h2 id="appeal-heading" className={heading}>
        {t("appeal.heading")}
      </h2>
      <p className="mt-2 whitespace-pre-wrap text-stone-900" data-testid="appeal-message" data-template-id={appeal.template_id}>
        {appeal.message}
      </p>

      {open ? (
        <>
          <p className="mt-2 text-stone-900" data-testid="appeal-due">
            {t("appeal.due", { date: formatDate(appeal.due_at) })}
          </p>
          <p
            className="mt-1 text-sm text-stone-700"
            data-testid="appeal-statements"
            data-submitted={appeal.statements_submitted}
            data-max={appeal.max_statements}
          >
            {t("appeal.statementsCount", { count: appeal.statements_submitted, max: appeal.max_statements })}
          </p>
          <div role="status" className="mt-2 min-h-6" data-testid="appeal-status">
            {sent ? <p className="font-medium text-emerald-900">{t("appeal.sent")}</p> : null}
          </div>

          {!claimed ? (
            <div className="mt-2 rounded-lg border border-stone-400 bg-stone-50 p-3" data-testid="appeal-claim-prompt">
              <p className="text-stone-900">{t("appeal.claimFirst")}</p>
              <button type="button" className={`${secondaryButton} mt-2`} onClick={focusClaim} data-testid="appeal-claim-button">
                {t("appeal.claimButton")}
              </button>
            </div>
          ) : atLimit ? (
            <p className="mt-2 text-stone-900" data-testid="appeal-limit-reached">
              {t("appeal.limitReached")}
            </p>
          ) : (
            <form ref={formRef} noValidate onSubmit={handleSubmit} className="mt-3 space-y-2" data-testid="appeal-form">
              <label htmlFor="appeal-statement" className={label}>
                {t("appeal.statementLabel")}
              </label>
              <p id="appeal-statement-hint" className={hint}>
                {t("appeal.statementHint", { max: APPEAL_STATEMENT_MAX })}
              </p>
              <textarea
                id="appeal-statement"
                ref={fieldRef}
                name="statement"
                rows={5}
                maxLength={APPEAL_STATEMENT_MAX}
                autoComplete="off"
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? "appeal-statement-hint appeal-error" : "appeal-statement-hint"}
                className={input}
                data-testid="appeal-statement"
              />
              {error ? (
                <p id="appeal-error" className={errorText} role="alert" data-testid="appeal-error" data-error={error}>
                  {error === "empty" ? t("appeal.errorEmpty") : t(ERROR_KEYS[error])}
                </p>
              ) : null}
              <button type="submit" className={primaryButton} disabled={busy} data-testid="appeal-submit">
                {busy ? t("appeal.submitting") : t("appeal.submit")}
              </button>
            </form>
          )}
        </>
      ) : (
        <p className="mt-2 font-medium text-stone-900" data-testid="appeal-outcome" data-outcome={appeal.outcome ?? "none"}>
          {appeal.outcome === "overturned"
            ? t("appeal.outcome.overturned")
            : appeal.outcome === "upheld"
              ? t("appeal.outcome.upheld")
              : t("appeal.outcome.decided")}
        </p>
      )}
    </section>
  );
}
