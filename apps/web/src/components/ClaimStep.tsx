"use client";

import { useRef, useState, type FormEvent } from "react";
import { t } from "@/i18n/messages";
import type { ClaimResult } from "./useOnboarding";
import { card, errorText, heading, input, label, primaryButton } from "./ui";

interface Props {
  claimed: boolean;
  onClaim: (email: string) => Promise<ClaimResult>;
}

/**
 * Email magic-link claim. The address is PII: it is read from an uncontrolled input at submit time, sent straight to
 * the API (which tokenizes it in the vault), then the field is cleared. It never enters React state, the case
 * reducer, logs or analytics.
 */
export function ClaimStep({ claimed, onClaim }: Props) {
  const formRef = useRef<HTMLFormElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<"link_sent" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const field = emailRef.current;
    if (!field || busy) return;
    const email = field.value.trim();
    if (email === "" || !field.checkValidity()) {
      setError(t("claim.errorInvalid"));
      field.focus();
      return;
    }
    setBusy(true);
    setError(null);
    const outcome = await onClaim(email);
    setBusy(false);
    if (outcome === "claimed" || outcome === "link_sent") {
      formRef.current?.reset();
      if (outcome === "link_sent") setResult("link_sent");
      return;
    }
    setError(outcome === "invalid" ? t("claim.errorInvalid") : t("claim.error"));
    field.focus();
  }

  return (
    <section aria-labelledby="claim-heading" className={card} data-testid="claim-step">
      <h2 id="claim-heading" className={heading}>
        {t("claim.heading")}
      </h2>
      <div role="status" data-testid="claim-status" data-claim-status={claimed ? "claimed" : (result ?? "none")}>
        {claimed ? (
          <p className="mt-2 text-stone-900">{t("claim.claimed")}</p>
        ) : result === "link_sent" ? (
          <p className="mt-2 text-stone-900">{t("claim.linkSent")}</p>
        ) : null}
      </div>
      {claimed ? null : (
        <>
          <p className="mt-1 text-sm text-stone-700">{t("claim.intro")}</p>
          <form ref={formRef} noValidate onSubmit={handleSubmit} className="mt-3 space-y-2" data-testid="claim-form">
            <label htmlFor="claim-email" className={label}>
              {t("claim.emailLabel")}
            </label>
            <div className="flex flex-wrap gap-2">
              <input
                id="claim-email"
                ref={emailRef}
                name="email"
                type="email"
                autoComplete="email"
                inputMode="email"
                spellCheck={false}
                maxLength={254}
                required
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? "claim-email-error" : undefined}
                className={`${input} min-w-0 flex-1`}
                data-testid="claim-email"
              />
              <button type="submit" className={primaryButton} disabled={busy} data-testid="claim-submit">
                {busy ? t("claim.submitting") : t("claim.submit")}
              </button>
            </div>
            {error ? (
              <p id="claim-email-error" className={errorText} data-testid="claim-error">
                {error}
              </p>
            ) : null}
          </form>
        </>
      )}
    </section>
  );
}
