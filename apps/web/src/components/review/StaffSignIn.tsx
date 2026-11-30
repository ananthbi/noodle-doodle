"use client";

import { useRef, useState, type FormEvent } from "react";
import { ApiError } from "@/api/client";
import { tr } from "@/i18n/reviewMessages";
import { DEV_ROLE_OPTIONS, DEV_SUBJECT_PATTERN, fetchDevStaffToken, type DevRole } from "@/lib/devStaffLogin";
import { card, errorText, heading, hint, input, label, primaryButton } from "../ui";

interface Props {
  apiBaseUrl: string;
  /** Server-decided: true only when the web server's runtime ENV is local|test. */
  devLogin: boolean;
  expired: boolean;
  onToken(token: string): boolean;
}

export function StaffSignIn({ apiBaseUrl, devLogin, expired, onToken }: Props) {
  const subjectRef = useRef<HTMLInputElement>(null);
  const [role, setRole] = useState<DevRole>("analyst");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const field = subjectRef.current;
    if (!field || busy) return;
    const subject = field.value.trim();
    if (!DEV_SUBJECT_PATTERN.test(subject)) {
      setError(tr("review.signIn.errorSubject"));
      field.focus();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const token = await fetchDevStaffToken(apiBaseUrl, subject, role);
      if (!onToken(token)) {
        setError(tr("review.signIn.errorToken"));
      }
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 404 ? tr("review.signIn.errorUnavailable") : tr("review.signIn.error"),
      );
      field.focus();
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="staff-signin-heading" className={card} data-testid="staff-signin">
      <h2 id="staff-signin-heading" className={heading}>
        {tr("review.signIn.heading")}
      </h2>
      {expired ? (
        <p role="status" className="mt-2 text-stone-900" data-testid="staff-session-expired">
          {tr("review.signIn.expired")}
        </p>
      ) : null}
      {devLogin ? (
        <form noValidate onSubmit={handleSubmit} className="mt-3 space-y-4" data-testid="dev-signin-form">
          <p
            className="rounded-lg border-2 border-amber-700 bg-amber-50 p-3 text-sm font-medium text-amber-950"
            data-testid="dev-signin-warning"
          >
            {tr("review.signIn.devWarning")}
          </p>
          <div>
            <label htmlFor="dev-signin-subject" className={label}>
              {tr("review.signIn.subjectLabel")}
            </label>
            <p id="dev-signin-subject-hint" className={hint}>
              {tr("review.signIn.subjectHint")}
            </p>
            <input
              id="dev-signin-subject"
              ref={subjectRef}
              name="subject"
              type="text"
              autoComplete="off"
              spellCheck={false}
              maxLength={200}
              required
              defaultValue="idp|analyst-0001"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "dev-signin-subject-hint dev-signin-error" : "dev-signin-subject-hint"}
              className={`${input} mt-1`}
              data-testid="dev-signin-subject"
            />
          </div>
          <fieldset>
            <legend className={label}>{tr("review.signIn.roleLegend")}</legend>
            <div className="mt-1 flex flex-wrap gap-4">
              {DEV_ROLE_OPTIONS.map((option) => (
                <label key={option} className="inline-flex min-h-11 items-center gap-2 text-stone-900">
                  <input
                    type="radio"
                    name="role"
                    value={option}
                    checked={role === option}
                    onChange={() => setRole(option)}
                    className="h-5 w-5 accent-emerald-800"
                    data-testid={`dev-signin-role-${option}`}
                  />
                  {tr(option === "analyst" ? "review.role.analyst" : "review.role.senior_analyst")}
                </label>
              ))}
            </div>
          </fieldset>
          {error ? (
            <p id="dev-signin-error" className={errorText} role="alert" data-testid="dev-signin-error">
              {error}
            </p>
          ) : null}
          <button type="submit" className={primaryButton} disabled={busy} data-testid="dev-signin-submit">
            {busy ? tr("review.signIn.submitting") : tr("review.signIn.submit")}
          </button>
        </form>
      ) : (
        <p className="mt-2 text-stone-900" data-testid="sso-unavailable">
          {tr("review.signIn.ssoUnavailable")}
        </p>
      )}
    </section>
  );
}
