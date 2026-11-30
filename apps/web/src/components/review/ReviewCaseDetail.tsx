"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { ApiError, newIdempotencyKey } from "@/api/client";
import type { PendingProposal, ReviewCaseEvidence } from "@/api/types";
import { tDynamic } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";
import { collectEvidenceRefs, formatAge, formatTimestamp, humanizeCode, isItemOpen } from "@/lib/review";
import { hasRole } from "@/lib/staffSession";
import { badge, badgeTone, card, dangerButton, heading, hint, input, label, linkText, primaryButton, secondaryButton } from "../ui";
import { DecisionForm } from "./DecisionForm";
import {
  AdvisorySummary,
  AppealSection,
  AuditSection,
  ChecksSection,
  DecisionsSection,
  PolicySection,
  ProfileSection,
  RiskSection,
  SignalsSection,
} from "./EvidencePack";
import { ProblemAlert } from "./ProblemAlert";
import { useReview } from "./ReviewContext";
import { recallQueueSearch, slaTone } from "./ReviewQueue";

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; pack: ReviewCaseEvidence }
  | { phase: "error"; error: ApiError };

export function ReviewCaseDetail({ caseId }: { caseId: string }) {
  const { client, announce, signOut } = useReview();
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [reloadCount, setReloadCount] = useState(0);
  const [result, setResult] = useState<string | null>(null);
  const [backHref, setBackHref] = useState("/review");
  const titleRef = useRef<HTMLHeadingElement>(null);
  const resultRef = useRef<HTMLParagraphElement>(null);
  const focusedOnce = useRef(false);

  useEffect(() => {
    const search = recallQueueSearch();
    setBackHref(search ? `/review?${search}` : "/review");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    client
      .getReviewCase(caseId, controller.signal)
      .then((pack) => {
        setState({ phase: "ready", pack });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 401) {
          signOut(true);
          return;
        }
        setState({ phase: "error", error: error instanceof ApiError ? error : new ApiError(0, "unknown") });
      });
    return () => controller.abort();
  }, [client, caseId, reloadCount, signOut]);

  // Focus the case title once when the page first loads (route change), not on every background reload.
  useEffect(() => {
    if (state.phase === "ready" && !focusedOnce.current) {
      focusedOnce.current = true;
      titleRef.current?.focus();
    }
  }, [state.phase]);

  useEffect(() => {
    if (result) resultRef.current?.focus();
  }, [result]);

  const reload = useCallback(() => setReloadCount((n) => n + 1), []);

  const handleDone = useCallback(
    (message: string) => {
      setResult(message);
      announce(message);
      reload();
    },
    [announce, reload],
  );

  return (
    <div className="space-y-6" data-testid="review-case" data-case-id={caseId}>
      <Link href={backHref} className={linkText} data-testid="review-back">
        {tr("review.case.back")}
      </Link>

      {state.phase === "loading" ? (
        <p role="status" className="text-stone-800" data-testid="review-case-loading">
          {tr("review.case.loading")}
        </p>
      ) : null}

      {state.phase === "error" ? (
        <div className="space-y-3">
          <ProblemAlert error={state.error} testId="review-case-error" />
          <button type="button" className={secondaryButton} onClick={reload} data-testid="review-case-retry">
            {tr("review.retry")}
          </button>
        </div>
      ) : null}

      {state.phase === "ready" ? (
        <CaseBody
          pack={state.pack}
          titleRef={titleRef}
          resultRef={resultRef}
          result={result}
          onReload={reload}
          onDone={handleDone}
        />
      ) : null}
    </div>
  );
}

function CaseBody({
  pack,
  titleRef,
  resultRef,
  result,
  onReload,
  onDone,
}: {
  pack: ReviewCaseEvidence;
  titleRef: RefObject<HTMLHeadingElement | null>;
  resultRef: RefObject<HTMLParagraphElement | null>;
  result: string | null;
  onReload(): void;
  onDone(message: string): void;
}) {
  const { session } = useReview();
  const item = pack.review_item;
  const open = isItemOpen(pack);
  const refs = useMemo(() => collectEvidenceRefs(pack), [pack]);
  const senior = hasRole(session, "senior_analyst");

  return (
    <>
      <header className={card} data-testid="review-case-header" data-kind={item.kind} data-open={open ? "true" : "false"}>
        <h2 ref={titleRef} tabIndex={-1} className="text-xl font-semibold text-stone-900 focus:outline-none" data-testid="review-case-title">
          {tr(item.kind === "appeal" ? "review.case.titleAppeal" : "review.case.titleReview")}{" "}
          <code translate="no" className="break-all font-mono text-base" data-testid="review-case-id">
            {pack.case.id}
          </code>
        </h2>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-sm text-stone-900">
          <span className={`${badge} ${badgeTone.neutral}`} data-testid="review-case-status">
            {humanizeCode(pack.case.status)}
          </span>
          <span className={`${badge} ${badgeTone[slaTone(item.sla_state)]}`} data-testid="review-case-sla" data-sla-state={item.sla_state}>
            {tr(`review.sla.${item.sla_state}`)}
          </span>
          <span>{tr("review.queue.due", { when: formatTimestamp(item.due_at) })}</span>
          <span>· {tr("review.case.age", { age: formatAge(item.age_seconds) })}</span>
          <span>
            · {tDynamic(`industry.${item.industry_id}`, "industry._unknown")} · {item.country} ·{" "}
            {tDynamic(`segment.${item.segment}`, "industry._unknown")}
          </span>
        </div>
        {result ? (
          <p
            ref={resultRef}
            tabIndex={-1}
            className="mt-3 rounded-lg border-2 border-emerald-700 bg-emerald-50 p-3 font-medium text-emerald-950 focus:outline focus:outline-2 focus:outline-emerald-900"
            data-testid="decision-result"
          >
            {result}
          </p>
        ) : null}
        {open ? <AssignmentControls pack={pack} onChanged={onReload} /> : (
          <p className="mt-3 text-stone-900" data-testid="review-case-closed">
            {tr("review.case.closed")}
          </p>
        )}
      </header>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="space-y-6">
          <ProfileSection pack={pack} />
          <SignalsSection pack={pack} />
          <ChecksSection pack={pack} />
          <RiskSection pack={pack} />
          <AppealSection pack={pack} />
          <DecisionsSection pack={pack} />
          <PolicySection pack={pack} />
          <AuditSection pack={pack} />
        </div>
        <aside className="space-y-6" aria-label={tr("review.case.decisionAside")}>
          <div className={card} data-testid="decision-panel">
            <DecisionArea pack={pack} open={open} senior={senior} onDone={onDone} onReload={onReload} />
          </div>
          {pack.reviewer_summary ? <AdvisorySummary summary={pack.reviewer_summary} refs={refs} /> : null}
        </aside>
      </div>
    </>
  );
}

function DecisionArea({
  pack,
  open,
  senior,
  onDone,
  onReload,
}: {
  pack: ReviewCaseEvidence;
  open: boolean;
  senior: boolean;
  onDone(message: string): void;
  onReload(): void;
}) {
  const item = pack.review_item;
  if (!open) {
    return <Notice testId="decision-unavailable-closed" text={tr("review.case.closed")} />;
  }
  if (!pack.approval_options) {
    return <Notice testId="decision-unavailable-policy" text={tr("review.case.noOptions")} />;
  }
  if (pack.pending_proposal) {
    return <ProposalReview pack={pack} proposal={pack.pending_proposal} senior={senior} onDone={onDone} onReload={onReload} />;
  }
  if (item.kind === "appeal" && !senior) {
    return <Notice testId="decision-unavailable-role" text={tr("review.case.appealSeniorOnly")} />;
  }
  if (!item.assigned_to_me) {
    return <Notice testId="decision-unavailable-assign" text={tr("review.case.assignFirst")} />;
  }
  return (
    <DecisionForm
      mode={item.kind === "appeal" ? "appeal" : "review"}
      pack={pack}
      options={pack.approval_options}
      onDone={onDone}
      onReload={onReload}
    />
  );
}

function Notice({ text, testId }: { text: string; testId: string }) {
  return (
    <>
      <h2 className={heading}>{tr("review.form.heading")}</h2>
      <p className="mt-2 text-stone-900" data-testid={testId}>
        {text}
      </p>
    </>
  );
}

/**
 * Assign / unassign / take over. Sends `expected_assignee` (optimistic concurrency) so two analysts can't both
 * claim an item; a 409 is shown and the pack is re-read.
 */
function AssignmentControls({ pack, onChanged }: { pack: ReviewCaseEvidence; onChanged(): void }) {
  const { client, session, announce, signOut } = useReview();
  const item = pack.review_item;
  const senior = hasRole(session, "senior_analyst");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const errorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  async function run(action: "assign" | "unassign") {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const assignment =
        action === "assign"
          ? await client.assign(
              pack.case.id,
              { review_item_id: item.review_item_id, assignee: "me", expected_assignee: item.assignee ?? null },
              newIdempotencyKey(),
            )
          : await client.unassign(
              pack.case.id,
              { review_item_id: item.review_item_id, expected_assignee: item.assignee ?? null },
              newIdempotencyKey(),
            );
      announce(assignment.assigned_to_me ? tr("review.assign.announceMine") : tr("review.assign.announceReleased"));
      onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        signOut(true);
        return;
      }
      setError(err instanceof ApiError ? err : new ApiError(0, "unknown"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-3 space-y-2" data-testid="assignment" data-assignee={item.assignee ?? ""} data-assigned-to-me={item.assigned_to_me ? "true" : "false"}>
      <p className="text-stone-900" data-testid="assignment-status">
        {item.assigned_to_me ? (
          tr("review.assign.mine")
        ) : item.assignee ? (
          <>
            {tr("review.assign.other")}{" "}
            <code translate="no" className="font-mono">
              {item.assignee}
            </code>
          </>
        ) : (
          tr("review.assign.none")
        )}
      </p>
      <div className="flex flex-wrap gap-2">
        {!item.assignee ? (
          <button type="button" className={primaryButton} disabled={busy} onClick={() => run("assign")} data-testid="assign-me">
            {tr("review.assign.assignMe")}
          </button>
        ) : null}
        {item.assigned_to_me || (item.assignee && senior) ? (
          <button type="button" className={secondaryButton} disabled={busy} onClick={() => run("unassign")} data-testid="unassign">
            {tr("review.assign.unassign")}
          </button>
        ) : null}
        {item.assignee && !item.assigned_to_me && senior ? (
          <button type="button" className={secondaryButton} disabled={busy} onClick={() => run("assign")} data-testid="take-over">
            {tr("review.assign.takeOver")}
          </button>
        ) : null}
      </div>
      {error ? (
        <div className="space-y-2">
          <ProblemAlert ref={errorRef} error={error} testId="assignment-problem" />
          <button type="button" className={secondaryButton} onClick={onChanged} data-testid="assignment-reload">
            {tr("review.reloadCase")}
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** P1 four-eyes: a different senior analyst confirms or rejects a decline proposal. */
function ProposalReview({
  pack,
  proposal,
  senior,
  onDone,
  onReload,
}: {
  pack: ReviewCaseEvidence;
  proposal: PendingProposal;
  senior: boolean;
  onDone(message: string): void;
  onReload(): void;
}) {
  const { client, session, signOut } = useReview();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const keys = useRef<Record<"confirm" | "reject", string>>({ confirm: newIdempotencyKey(), reject: newIdempotencyKey() });
  const errorRef = useRef<HTMLDivElement>(null);
  const ownProposal = proposal.proposed_by === session.subject;

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  async function decide(confirm: boolean) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const trimmed = note.trim();
      const res = await client.confirmDecision(
        pack.case.id,
        { proposal_id: proposal.proposal_id, confirm, ...(trimmed ? { note: trimmed } : {}) },
        keys.current[confirm ? "confirm" : "reject"],
      );
      onDone(res.status === "decided" ? tr("review.proposal.confirmed") : tr("review.proposal.rejected"));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        signOut(true);
        return;
      }
      setError(err instanceof ApiError ? err : new ApiError(0, "unknown"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="proposal-heading" data-testid="proposal-review" data-proposal-id={proposal.proposal_id}>
      <h2 id="proposal-heading" className={heading}>
        {tr("review.proposal.heading")}
      </h2>
      <p className="mt-2 text-stone-900">
        {tr("review.proposal.summary", {
          subject: proposal.proposed_by,
          reason: proposal.reason_code,
          when: formatTimestamp(proposal.proposed_at),
        })}
      </p>
      {error ? (
        <div className="mt-3 space-y-2">
          <ProblemAlert ref={errorRef} error={error} testId="proposal-problem" />
          <button type="button" className={secondaryButton} onClick={onReload}>
            {tr("review.reloadCase")}
          </button>
        </div>
      ) : null}
      {!senior ? (
        <p className="mt-2 text-stone-900" data-testid="proposal-senior-only">
          {tr("review.proposal.seniorOnly")}
        </p>
      ) : ownProposal ? (
        <p className="mt-2 text-stone-900" data-testid="proposal-own">
          {tr("review.proposal.own")}
        </p>
      ) : (
        <div className="mt-3 space-y-3">
          <div>
            <label htmlFor="proposal-note" className={label}>
              {tr("review.form.noteLabel")}
            </label>
            <p id="proposal-note-hint" className={hint}>
              {tr("review.form.noteHint", { max: 2000 })}
            </p>
            <textarea
              id="proposal-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={3}
              maxLength={2000}
              aria-describedby="proposal-note-hint"
              className={`${input} mt-1`}
              data-testid="proposal-note"
            />
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={dangerButton} disabled={busy} onClick={() => decide(true)} data-testid="proposal-confirm">
              {tr("review.proposal.confirm")}
            </button>
            <button type="button" className={secondaryButton} disabled={busy} onClick={() => decide(false)} data-testid="proposal-reject">
              {tr("review.proposal.reject")}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
