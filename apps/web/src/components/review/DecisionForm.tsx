"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, newIdempotencyKey } from "@/api/client";
import type { AppealDecisionRequest, ApprovalOptions, ReviewCaseEvidence, ReviewDecisionRequest, SummaryAgreement } from "@/api/types";
import { tr, type ReviewMessageKey } from "@/i18n/reviewMessages";
import { formatMoney, fromMinorUnits } from "@/lib/format";
import { NOTE_MAX, humanizeCode, validateApproval, validateNote, type ApprovalPayload, type FormError } from "@/lib/review";
import { errorText, heading, hint, input, label, linkText, primaryButton, secondaryButton } from "../ui";
import { ProblemAlert } from "./ProblemAlert";
import { useReview } from "./ReviewContext";

export type DecisionMode = "review" | "appeal";
type Outcome = "approve" | "decline" | "overturn" | "uphold";

const OUTCOMES: Record<DecisionMode, readonly Outcome[]> = {
  review: ["approve", "decline"],
  appeal: ["overturn", "uphold"],
};

const OUTCOME_LABEL: Record<Outcome, ReviewMessageKey> = {
  approve: "review.form.outcome.approve",
  decline: "review.form.outcome.decline",
  overturn: "review.form.outcome.overturn",
  uphold: "review.form.outcome.uphold",
};

/** Approve and overturn grant a T2 account, so they take the pinned limit and conditions. */
const GRANTS: ReadonlySet<Outcome> = new Set<Outcome>(["approve", "overturn"]);

function reasonCodesFor(outcome: Outcome, options: ApprovalOptions): readonly string[] {
  switch (outcome) {
    case "approve":
      return options.reason_codes.approve;
    case "decline":
      return options.reason_codes.decline;
    case "overturn":
      return options.reason_codes.appeal_overturn;
    case "uphold":
      return options.reason_codes.appeal_uphold;
  }
}

function noteRequired(outcome: Outcome): boolean {
  return outcome !== "approve";
}

const FIELD_IDS: Record<string, string> = {
  outcome: "decision-outcome-0",
  reason: "decision-reason",
  limit: "decision-limit",
  conditions: "decision-conditions",
  note: "decision-note",
};

interface Props {
  mode: DecisionMode;
  pack: ReviewCaseEvidence;
  options: ApprovalOptions;
  /** Called after the API accepted the decision, with the message to show and announce. */
  onDone(message: string): void;
  /** Re-read the pack (after a conflict). */
  onReload(): void;
}

/**
 * Analyst decision form. Nothing is pre-selected (no default outcome or reason: the analyst decides, the advisory
 * summary never fills anything in). Bounds come from the pinned bundle via `approval_options`; the API re-checks
 * them and a 422 `decision_outside_policy` is shown with its field errors. A review step before the final submit
 * satisfies WCAG 2.2 SC 3.3.4 (error prevention for consequential actions).
 */
export function DecisionForm({ mode, pack, options, onDone, onReload }: Props) {
  const { client, signOut } = useReview();
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [reason, setReason] = useState("");
  const [limit, setLimit] = useState("");
  const [extras, setExtras] = useState<readonly string[]>([]);
  const [note, setNote] = useState("");
  const [agreement, setAgreement] = useState<SummaryAgreement | "">("");
  const [step, setStep] = useState<"edit" | "confirm">("edit");
  const [errors, setErrors] = useState<readonly FormError[]>([]);
  const [apiError, setApiError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [request, setRequest] = useState<{ body: ReviewDecisionRequest | AppealDecisionRequest; key: string } | null>(null);
  const summaryRef = useRef<HTMLDivElement>(null);
  const confirmHeadingRef = useRef<HTMLHeadingElement>(null);
  const problemRef = useRef<HTMLDivElement>(null);
  const formHeadingRef = useRef<HTMLHeadingElement>(null);
  const [focus, setFocus] = useState<"summary" | "confirm" | "problem" | "form" | null>(null);

  useEffect(() => {
    if (!focus) return;
    const target =
      focus === "summary"
        ? summaryRef.current
        : focus === "confirm"
          ? confirmHeadingRef.current
          : focus === "problem"
            ? problemRef.current
            : formHeadingRef.current;
    if (target) {
      target.focus();
      setFocus(null);
    }
  }, [focus, step, errors, apiError]);

  const reasons = outcome ? reasonCodesFor(outcome, options) : [];
  const grants = outcome !== null && GRANTS.has(outcome);
  const maxLimit = options.max_monthly_limit;
  const errorFor = (field: string) => errors.find((e) => e.field === field);

  function chooseOutcome(next: Outcome) {
    setOutcome(next);
    setReason("");
    setErrors([]);
  }

  function handleReview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found: FormError[] = [];
    let approval: ApprovalPayload | null = null;
    if (!outcome) {
      found.push({ field: "outcome", key: "review.form.errorOutcome" });
    } else {
      if (GRANTS.has(outcome)) {
        const result = validateApproval({ reasonCode: reason, limitMajor: limit, additionalConditions: extras }, options, reasons);
        found.push(...result.errors);
        approval = result.payload;
      } else if (!reasons.includes(reason)) {
        found.push({ field: "reason", key: "review.form.errorReason" });
      }
      const noteError = validateNote(note, noteRequired(outcome));
      if (noteError) found.push({ field: "note", key: noteError });
    }
    setErrors(found);
    setApiError(null);
    if (found.length > 0 || !outcome) {
      setFocus("summary");
      return;
    }
    const trimmedNote = note.trim();
    const agreementField = agreement ? { summary_agreement: agreement } : {};
    let body: ReviewDecisionRequest | AppealDecisionRequest;
    if (mode === "review") {
      body =
        outcome === "approve"
          ? {
              outcome: "approve",
              review_item_id: pack.review_item.review_item_id,
              tier: "T2_CONDITIONAL",
              reason_code: reason,
              ...(approval?.monthly_limit ? { monthly_limit: approval.monthly_limit } : {}),
              ...(approval?.additional_condition_codes ? { additional_condition_codes: approval.additional_condition_codes } : {}),
              ...(trimmedNote ? { note: trimmedNote } : {}),
              ...agreementField,
            }
          : {
              outcome: "decline",
              review_item_id: pack.review_item.review_item_id,
              reason_code: reason,
              note: trimmedNote,
              ...agreementField,
            };
    } else {
      const appealId = pack.appeal?.id ?? pack.review_item.appeal_id ?? "";
      body =
        outcome === "overturn"
          ? {
              outcome: "overturn",
              appeal_id: appealId,
              reason_code: reason,
              note: trimmedNote,
              ...(approval?.monthly_limit ? { monthly_limit: approval.monthly_limit } : {}),
              ...(approval?.additional_condition_codes ? { additional_condition_codes: approval.additional_condition_codes } : {}),
              ...agreementField,
            }
          : { outcome: "uphold", appeal_id: appealId, reason_code: reason, note: trimmedNote, ...agreementField };
    }
    // Same body on retry -> same Idempotency-Key, so a lost response never records two decisions.
    setRequest((previous) =>
      previous && JSON.stringify(previous.body) === JSON.stringify(body) ? previous : { body, key: newIdempotencyKey() },
    );
    setStep("confirm");
    setFocus("confirm");
  }

  async function handleConfirm() {
    if (!request || busy) return;
    setBusy(true);
    setApiError(null);
    try {
      if (mode === "review") {
        const result = await client.decide(pack.case.id, request.body as ReviewDecisionRequest, request.key);
        onDone(
          result.status === "awaiting_second_approval"
            ? tr("review.form.resultProposed")
            : tr("review.form.resultDecided", { status: humanizeCode(result.case_status) }),
        );
      } else {
        const result = await client.decideAppeal(pack.case.id, request.body as AppealDecisionRequest, request.key);
        onDone(tr(result.outcome === "overturned" ? "review.form.resultOverturned" : "review.form.resultUpheld"));
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        signOut(true);
        return;
      }
      setApiError(error instanceof ApiError ? error : new ApiError(0, "unknown"));
      setFocus("problem");
    } finally {
      setBusy(false);
    }
  }

  function backToEdit() {
    setStep("edit");
    setFocus("form");
  }

  const conflict =
    apiError !== null &&
    (apiError.code === "review_assignment_conflict" ||
      apiError.code === "review_item_not_open" ||
      apiError.code === "appeal_closed");

  return (
    <section aria-labelledby="decision-form-heading" data-testid="decision-form" data-mode={mode} data-step={step}>
      <h2 id="decision-form-heading" ref={formHeadingRef} tabIndex={-1} className={heading}>
        {tr(mode === "review" ? "review.form.heading" : "review.form.appealHeading")}
      </h2>

      {apiError ? (
        <div className="mt-3 space-y-2">
          <ProblemAlert ref={problemRef} error={apiError} testId="decision-problem" />
          {conflict ? (
            <button type="button" className={secondaryButton} onClick={onReload} data-testid="decision-reload">
              {tr("review.reloadCase")}
            </button>
          ) : null}
        </div>
      ) : null}

      {step === "confirm" && request && outcome ? (
        <div className="mt-3 space-y-3" data-testid="decision-confirm-step">
          <h3 ref={confirmHeadingRef} tabIndex={-1} className="font-semibold text-stone-900 focus:outline-none">
            {tr("review.form.confirmHeading")}
          </h3>
          <dl className="text-sm text-stone-900">
            <div>
              <dt className="inline font-medium">{tr("review.form.outcomeLegend")}: </dt>
              <dd className="inline" data-testid="decision-confirm-outcome">
                {tr(OUTCOME_LABEL[outcome])}
              </dd>
            </div>
            <div>
              <dt className="inline font-medium">{tr("review.form.reasonLabel")}: </dt>
              <dd className="inline">
                <code className="font-mono">{reason}</code>
              </dd>
            </div>
            {grants ? (
              <div>
                <dt className="inline font-medium">{tr("review.form.limitLabel")}: </dt>
                <dd className="inline" data-testid="decision-confirm-limit">
                  {"monthly_limit" in request.body && request.body.monthly_limit
                    ? formatMoney(request.body.monthly_limit)
                    : formatMoney(maxLimit)}
                </dd>
              </div>
            ) : null}
          </dl>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primaryButton} onClick={handleConfirm} disabled={busy} data-testid="decision-confirm">
              {busy ? tr("review.form.submitting") : tr("review.form.confirm")}
            </button>
            <button type="button" className={secondaryButton} onClick={backToEdit} disabled={busy} data-testid="decision-back">
              {tr("review.form.back")}
            </button>
          </div>
        </div>
      ) : null}

      <form noValidate onSubmit={handleReview} className="mt-3 space-y-4" hidden={step === "confirm"} data-testid="decision-edit">
        {errors.length > 0 ? (
          <div
            ref={summaryRef}
            tabIndex={-1}
            role="alert"
            className="rounded-lg border-2 border-red-700 bg-red-50 p-3 text-red-900"
            data-testid="decision-error-summary"
          >
            <p className="font-semibold">{tr("review.form.errorSummary")}</p>
            <ul className="mt-1 list-disc pl-5 text-sm">
              {errors.map((e) => (
                <li key={`${e.field}-${e.key}`}>
                  <a href={`#${FIELD_IDS[e.field] ?? "decision-form-heading"}`} className={linkText}>
                    {tr(e.key, { max: formatMoney(maxLimit) })}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        <fieldset>
          <legend className={label}>{tr("review.form.outcomeLegend")}</legend>
          <div className="mt-1 flex flex-wrap gap-4">
            {OUTCOMES[mode].map((option, index) => (
              <label key={option} className="inline-flex min-h-11 items-center gap-2 text-stone-900">
                <input
                  id={`decision-outcome-${index}`}
                  type="radio"
                  name="outcome"
                  value={option}
                  checked={outcome === option}
                  onChange={() => chooseOutcome(option)}
                  aria-describedby={errorFor("outcome") ? "decision-outcome-error" : undefined}
                  className="h-5 w-5 accent-emerald-800"
                  data-testid={`decision-outcome-${option}`}
                />
                {tr(OUTCOME_LABEL[option])}
              </label>
            ))}
          </div>
          {errorFor("outcome") ? (
            <p id="decision-outcome-error" className={errorText}>
              {tr("review.form.errorOutcome")}
            </p>
          ) : null}
        </fieldset>

        {outcome ? (
          <>
            <div>
              <label htmlFor="decision-reason" className={label}>
                {tr("review.form.reasonLabel")}
              </label>
              <select
                id="decision-reason"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                aria-invalid={errorFor("reason") ? true : undefined}
                aria-describedby={errorFor("reason") ? "decision-reason-error" : undefined}
                className={`${input} mt-1`}
                data-testid="decision-reason"
              >
                <option value="">{tr("review.form.reasonPlaceholder")}</option>
                {reasons.map((code) => (
                  <option key={code} value={code}>
                    {humanizeCode(code)} ({code})
                  </option>
                ))}
              </select>
              {errorFor("reason") ? (
                <p id="decision-reason-error" className={errorText}>
                  {tr("review.form.errorReason")}
                </p>
              ) : null}
              {reasons.length === 0 ? <p className={hint}>{tr("review.form.noReasons")}</p> : null}
            </div>

            {grants ? (
              <>
                <div>
                  <label htmlFor="decision-limit" className={label}>
                    {tr("review.form.limitLabel")}
                  </label>
                  <p id="decision-limit-hint" className={hint} data-testid="decision-limit-hint">
                    {tr("review.form.limitHint", { max: formatMoney(maxLimit), currency: maxLimit.currency })}
                  </p>
                  <input
                    id="decision-limit"
                    type="text"
                    inputMode="decimal"
                    autoComplete="off"
                    value={limit}
                    placeholder={String(fromMinorUnits(maxLimit))}
                    onChange={(e) => setLimit(e.target.value)}
                    aria-invalid={errorFor("limit") ? true : undefined}
                    aria-describedby={errorFor("limit") ? "decision-limit-hint decision-limit-error" : "decision-limit-hint"}
                    className={`${input} mt-1 max-w-xs`}
                    data-testid="decision-limit-input"
                  />
                  {errorFor("limit") ? (
                    <p id="decision-limit-error" className={errorText}>
                      {tr(errorFor("limit")!.key, { max: formatMoney(maxLimit) })}
                    </p>
                  ) : null}
                </div>

                <fieldset id="decision-conditions" tabIndex={-1}>
                  <legend className={label}>{tr("review.form.conditionsLegend")}</legend>
                  {options.mandatory_conditions.length > 0 ? (
                    <ul className="mt-1 space-y-1 text-sm text-stone-900">
                      {options.mandatory_conditions.map((c) => (
                        <li key={c.code} data-testid={`decision-condition-mandatory-${c.code}`}>
                          <span className="font-medium">{tr("review.form.alwaysApplies")}</span> {c.text}{" "}
                          <code className="font-mono text-xs">({c.code})</code>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {options.optional_conditions.length > 0 ? (
                    <div className="mt-2 space-y-1">
                      {options.optional_conditions.map((c) => (
                        <label key={c.code} className="flex min-h-11 items-start gap-2 text-sm text-stone-900">
                          <input
                            type="checkbox"
                            checked={extras.includes(c.code)}
                            onChange={(e) =>
                              setExtras((current) =>
                                e.target.checked ? [...current, c.code] : current.filter((code) => code !== c.code),
                              )
                            }
                            className="mt-1 h-5 w-5 accent-emerald-800"
                            data-testid={`decision-condition-${c.code}`}
                          />
                          <span>
                            {c.text} <code className="font-mono text-xs">({c.code})</code>
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : options.mandatory_conditions.length === 0 ? (
                    <p className={hint}>{tr("review.form.noConditions")}</p>
                  ) : null}
                </fieldset>
              </>
            ) : null}

            {mode === "review" && outcome === "decline" && options.four_eyes_required_for_decline ? (
              <p className="rounded-lg border border-sky-700 bg-sky-50 p-3 text-sm text-sky-950" data-testid="decision-four-eyes-note">
                {tr("review.form.fourEyes")}
              </p>
            ) : null}

            <div>
              <label htmlFor="decision-note" className={label}>
                {tr(noteRequired(outcome) ? "review.form.noteLabelRequired" : "review.form.noteLabel")}
              </label>
              <p id="decision-note-hint" className={hint}>
                {tr("review.form.noteHint", { max: NOTE_MAX })}
              </p>
              <textarea
                id="decision-note"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={4}
                maxLength={NOTE_MAX}
                required={noteRequired(outcome)}
                aria-invalid={errorFor("note") ? true : undefined}
                aria-describedby={errorFor("note") ? "decision-note-hint decision-note-error" : "decision-note-hint"}
                className={`${input} mt-1`}
                data-testid="decision-note"
              />
              {errorFor("note") ? (
                <p id="decision-note-error" className={errorText}>
                  {tr(errorFor("note")!.key, { max: NOTE_MAX })}
                </p>
              ) : null}
            </div>

            {pack.reviewer_summary ? (
              <fieldset>
                <legend className={label}>{tr("review.form.agreementLegend")}</legend>
                <p className={hint}>{tr("review.form.agreementHint")}</p>
                <div className="mt-1 flex flex-wrap gap-4">
                  {(["agree", "disagree", "not_used"] as const).map((value) => (
                    <label key={value} className="inline-flex min-h-11 items-center gap-2 text-stone-900">
                      <input
                        type="radio"
                        name="summary_agreement"
                        value={value}
                        checked={agreement === value}
                        onChange={() => setAgreement(value)}
                        className="h-5 w-5 accent-emerald-800"
                        data-testid={`decision-agreement-${value}`}
                      />
                      {tr(`review.form.agreement.${value}`)}
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : null}
          </>
        ) : null}

        <button type="submit" className={primaryButton} data-testid="decision-review">
          {tr("review.form.review")}
        </button>
      </form>
    </section>
  );
}
