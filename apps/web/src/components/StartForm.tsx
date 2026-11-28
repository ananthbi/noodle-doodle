"use client";

import { useRef, useState, type FormEvent } from "react";
import { t } from "@/i18n/messages";
import { normaliseMerchantUrl } from "@/lib/safeUrl";
import { card, errorText, heading, hint, input, label, primaryButton } from "./ui";

const MAX_DESCRIPTION = 3500; // leaves room for the URL inside the 4000-char message limit

interface Props {
  onStart: (description: string, url: string | null) => Promise<boolean>;
}

export function StartForm({ onStart }: Props) {
  const descriptionRef = useRef<HTMLTextAreaElement>(null);
  const urlRef = useRef<HTMLInputElement>(null);
  const [descriptionError, setDescriptionError] = useState<string | null>(null);
  const [urlError, setUrlError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    const description = descriptionRef.current?.value.trim() ?? "";
    const rawUrl = urlRef.current?.value ?? "";

    let dError: string | null = null;
    if (description === "") dError = t("start.errorEmpty");
    else if (description.length > MAX_DESCRIPTION) dError = t("start.errorTooLong", { max: MAX_DESCRIPTION });
    const url = normaliseMerchantUrl(rawUrl);
    const uError = rawUrl.trim() !== "" && url === null ? t("start.errorUrl") : null;

    setDescriptionError(dError);
    setUrlError(uError);
    setFormError(null);
    if (dError) {
      descriptionRef.current?.focus();
      return;
    }
    if (uError) {
      urlRef.current?.focus();
      return;
    }

    setSubmitting(true);
    const ok = await onStart(description, url);
    if (!ok) {
      setSubmitting(false);
      setFormError(t("start.errorGeneric"));
    }
  }

  return (
    <section aria-labelledby="start-heading" className={card} data-testid="start-step">
      <h2 id="start-heading" className={heading}>
        {t("start.heading")}
      </h2>
      <form noValidate onSubmit={handleSubmit} className="mt-4 space-y-5" data-testid="start-form">
        <div>
          <label htmlFor="start-description" className={label}>
            {t("start.descriptionLabel")}
          </label>
          <p id="start-description-hint" className={hint}>
            {t("start.descriptionHint")}
          </p>
          <textarea
            id="start-description"
            ref={descriptionRef}
            name="description"
            rows={4}
            required
            maxLength={MAX_DESCRIPTION}
            aria-invalid={descriptionError ? true : undefined}
            aria-describedby={
              descriptionError ? "start-description-hint start-description-error" : "start-description-hint"
            }
            className={`${input} mt-2`}
            data-testid="start-description"
          />
          {descriptionError ? (
            <p id="start-description-error" className={errorText} data-testid="start-description-error">
              {descriptionError}
            </p>
          ) : null}
        </div>
        <div>
          <label htmlFor="start-url" className={label}>
            {t("start.urlLabel")}
          </label>
          <p id="start-url-hint" className={hint}>
            {t("start.urlHint")}
          </p>
          <input
            id="start-url"
            ref={urlRef}
            name="url"
            type="text"
            inputMode="url"
            autoComplete="url"
            spellCheck={false}
            maxLength={400}
            aria-invalid={urlError ? true : undefined}
            aria-describedby={urlError ? "start-url-hint start-url-error" : "start-url-hint"}
            className={`${input} mt-2`}
            data-testid="start-url"
          />
          {urlError ? (
            <p id="start-url-error" className={errorText} data-testid="start-url-error">
              {urlError}
            </p>
          ) : null}
        </div>
        {formError ? (
          <p role="alert" className={errorText} data-testid="start-error">
            {formError}
          </p>
        ) : null}
        <button type="submit" className={primaryButton} disabled={submitting} data-testid="start-submit">
          {submitting ? t("start.submitting") : t("start.submit")}
        </button>
      </form>
    </section>
  );
}
