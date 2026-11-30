"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "@/api/client";
import type { ReviewQueueItem, ReviewQueuePage, SlaState } from "@/api/types";
import { tDynamic } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";
import {
  DEFAULT_FILTERS,
  filtersFromSearch,
  filtersToQuery,
  filtersToSearch,
  formatAge,
  formatTimestamp,
  humanizeCode,
  type QueueFilters,
} from "@/lib/review";
import { hasRole } from "@/lib/staffSession";
import { badge, badgeTone, card, heading, input, label, linkText, primaryButton, secondaryButton, tableCell, tableHead } from "../ui";
import { ProblemAlert } from "./ProblemAlert";
import { useReview } from "./ReviewContext";

const INDUSTRIES = [
  "retail_goods",
  "food_beverage",
  "digital_creator",
  "professional_services",
  "saas_software",
  "travel_ticketing",
  "cbd_nutraceutical",
] as const;
const COUNTRIES = ["US", "CA"] as const;
const QUEUE_SEARCH_KEY = "onboardkit.review.queueSearch";

export function slaTone(state: SlaState): keyof typeof badgeTone {
  return state === "breached" ? "danger" : state === "due_soon" ? "warn" : "ok";
}

/** Remember the queue URL so the case page's "Back to queue" returns to the same filters and page. */
export function rememberQueueSearch(search: string): void {
  try {
    window.sessionStorage.setItem(QUEUE_SEARCH_KEY, search);
  } catch {
    // ignore
  }
}

export function recallQueueSearch(): string {
  try {
    return window.sessionStorage.getItem(QUEUE_SEARCH_KEY) ?? "";
  } catch {
    return "";
  }
}

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; page: ReviewQueuePage }
  | { phase: "error"; error: ApiError };

export function ReviewQueue({ initialFilters }: { initialFilters: QueueFilters }) {
  const { client, session, announce, signOut } = useReview();
  const senior = hasRole(session, "senior_analyst");
  const [filters, setFilters] = useState<QueueFilters>(initialFilters);
  /** Cursors of the pages before the current one (keyset pagination has no "previous" cursor). */
  const [history, setHistory] = useState<readonly (string | null)[]>([]);
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [reloadCount, setReloadCount] = useState(0);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const moveFocusToHeading = useRef(false);

  // Filters and page live in the URL so a refresh (or a shared link) shows the same view.
  useEffect(() => {
    const search = filtersToSearch(filters).toString();
    const url = search ? `/review?${search}` : "/review";
    window.history.replaceState(null, "", url);
    rememberQueueSearch(search);
  }, [filters]);

  useEffect(() => {
    const controller = new AbortController();
    setState({ phase: "loading" });
    client
      .listReviewQueue(filtersToQuery(filters), controller.signal)
      .then((page) => {
        setState({ phase: "ready", page });
        announce(
          page.items.length === 0 ? tr("review.queue.announceEmpty") : tr("review.queue.announceLoaded", { count: page.items.length }),
        );
        if (moveFocusToHeading.current) {
          moveFocusToHeading.current = false;
          headingRef.current?.focus();
        }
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
  }, [client, filters, announce, signOut, reloadCount]);

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const search = new URLSearchParams();
    for (const [key, value] of data.entries()) {
      if (typeof value === "string" && value.trim() !== "") search.set(key, value.trim());
    }
    // A specific analyst subject (senior only) replaces the assignee choice.
    const subject = search.get("assignee_subject");
    if (subject) search.set("assignee", subject);
    search.delete("assignee_subject");
    setHistory([]);
    setFilters(filtersFromSearch(search));
  }

  function resetFilters() {
    setHistory([]);
    setFilters(DEFAULT_FILTERS);
  }

  const goNext = useCallback(
    (cursor: string) => {
      moveFocusToHeading.current = true;
      setHistory((h) => [...h, filters.cursor]);
      setFilters((f) => ({ ...f, cursor }));
    },
    [filters.cursor],
  );

  const goPrevious = useCallback(() => {
    if (history.length === 0) return;
    moveFocusToHeading.current = true;
    const previous = history[history.length - 1] ?? null;
    setHistory(history.slice(0, -1));
    setFilters((f) => ({ ...f, cursor: previous }));
  }, [history]);

  const goFirst = useCallback(() => {
    moveFocusToHeading.current = true;
    setHistory([]);
    setFilters((f) => ({ ...f, cursor: null }));
  }, []);

  const assigneeChoice = ["any", "me", "unassigned"].includes(filters.assignee) ? filters.assignee : "any";
  const assigneeSubject = assigneeChoice === filters.assignee ? "" : filters.assignee;

  return (
    <div className="space-y-6" data-testid="review-queue">
      <form
        onSubmit={applyFilters}
        className={`${card} grid gap-4 sm:grid-cols-2 lg:grid-cols-4`}
        aria-labelledby="queue-filters-heading"
        data-testid="queue-filters"
        // Re-mount on reset so the uncontrolled fields show the new values.
        key={filtersToSearch({ ...filters, cursor: null }).toString()}
      >
        <h2 id="queue-filters-heading" className={`${heading} sm:col-span-2 lg:col-span-4`}>
          {tr("review.queue.filtersHeading")}
        </h2>
        <div>
          <label htmlFor="filter-kind" className={label}>
            {tr("review.queue.filterKind")}
          </label>
          <select id="filter-kind" name="kind" defaultValue={filters.kind ?? ""} className={`${input} mt-1`} data-testid="filter-kind">
            <option value="">{tr("review.queue.any")}</option>
            <option value="review">{tr("review.kind.review")}</option>
            <option value="appeal">{tr("review.kind.appeal")}</option>
          </select>
        </div>
        <div>
          <label htmlFor="filter-industry" className={label}>
            {tr("review.queue.filterIndustry")}
          </label>
          <select
            id="filter-industry"
            name="industry"
            defaultValue={filters.industry ?? ""}
            className={`${input} mt-1`}
            data-testid="filter-industry"
          >
            <option value="">{tr("review.queue.any")}</option>
            {INDUSTRIES.map((id) => (
              <option key={id} value={id}>
                {tDynamic(`industry.${id}`, "industry._unknown")}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="filter-country" className={label}>
            {tr("review.queue.filterCountry")}
          </label>
          <select
            id="filter-country"
            name="country"
            defaultValue={filters.country ?? ""}
            className={`${input} mt-1`}
            data-testid="filter-country"
          >
            <option value="">{tr("review.queue.any")}</option>
            {COUNTRIES.map((code) => (
              <option key={code} value={code}>
                {tDynamic(`country.${code}`, "industry._unknown")}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="filter-sla" className={label}>
            {tr("review.queue.filterSla")}
          </label>
          <select
            id="filter-sla"
            name="sla_state"
            defaultValue={filters.slaState ?? ""}
            className={`${input} mt-1`}
            data-testid="filter-sla"
          >
            <option value="">{tr("review.queue.any")}</option>
            <option value="breached">{tr("review.sla.breached")}</option>
            <option value="due_soon">{tr("review.sla.due_soon")}</option>
            <option value="ok">{tr("review.sla.ok")}</option>
          </select>
        </div>
        <div>
          <label htmlFor="filter-assignee" className={label}>
            {tr("review.queue.filterAssignee")}
          </label>
          <select
            id="filter-assignee"
            name="assignee"
            defaultValue={assigneeChoice}
            className={`${input} mt-1`}
            data-testid="filter-assignee"
          >
            <option value="any">{tr("review.queue.assigneeAny")}</option>
            <option value="me">{tr("review.queue.assigneeMe")}</option>
            <option value="unassigned">{tr("review.queue.assigneeUnassigned")}</option>
          </select>
        </div>
        {senior ? (
          <div>
            <label htmlFor="filter-assignee-subject" className={label}>
              {tr("review.queue.filterAssigneeSubject")}
            </label>
            <input
              id="filter-assignee-subject"
              name="assignee_subject"
              type="text"
              autoComplete="off"
              spellCheck={false}
              maxLength={255}
              pattern="[A-Za-z0-9|._:\-]{1,255}"
              defaultValue={assigneeSubject}
              className={`${input} mt-1`}
              data-testid="filter-assignee-subject"
            />
          </div>
        ) : null}
        <div>
          <label htmlFor="filter-min-age" className={label}>
            {tr("review.queue.filterMinAge")}
          </label>
          <input
            id="filter-min-age"
            name="min_age_hours"
            type="number"
            inputMode="numeric"
            min={0}
            max={8760}
            step={1}
            defaultValue={filters.minAgeHours ?? ""}
            className={`${input} mt-1`}
            data-testid="filter-min-age"
          />
        </div>
        <div>
          <label htmlFor="filter-max-age" className={label}>
            {tr("review.queue.filterMaxAge")}
          </label>
          <input
            id="filter-max-age"
            name="max_age_hours"
            type="number"
            inputMode="numeric"
            min={0}
            max={8760}
            step={1}
            defaultValue={filters.maxAgeHours ?? ""}
            className={`${input} mt-1`}
            data-testid="filter-max-age"
          />
        </div>
        <div>
          <label htmlFor="filter-sort" className={label}>
            {tr("review.queue.sort")}
          </label>
          <select id="filter-sort" name="sort" defaultValue={filters.sort} className={`${input} mt-1`} data-testid="filter-sort">
            <option value="due_at">{tr("review.queue.sortDue")}</option>
            <option value="opened_at">{tr("review.queue.sortOpened")}</option>
          </select>
        </div>
        <div className="flex flex-wrap items-end gap-2 sm:col-span-2 lg:col-span-4">
          <button type="submit" className={primaryButton} data-testid="filter-apply">
            {tr("review.queue.apply")}
          </button>
          <button type="button" className={secondaryButton} onClick={resetFilters} data-testid="filter-reset">
            {tr("review.queue.reset")}
          </button>
        </div>
      </form>

      <section aria-labelledby="queue-heading" className={card}>
        <h2 id="queue-heading" ref={headingRef} tabIndex={-1} className={heading}>
          {tr("review.queue.heading")}
        </h2>
        {state.phase === "loading" ? (
          <p role="status" className="mt-2 text-stone-800" data-testid="queue-loading">
            {tr("review.queue.loading")}
          </p>
        ) : null}
        {state.phase === "error" ? (
          <div className="mt-3 space-y-3">
            <ProblemAlert error={state.error} testId="queue-error" />
            <button type="button" className={secondaryButton} onClick={() => setReloadCount((n) => n + 1)} data-testid="queue-retry">
              {tr("review.retry")}
            </button>
          </div>
        ) : null}
        {state.phase === "ready" ? (
          <>
            {state.page.items.length === 0 ? (
              <p className="mt-2 text-stone-900" data-testid="queue-empty">
                {tr("review.queue.empty")}
              </p>
            ) : (
              <QueueTable items={state.page.items} />
            )}
            <nav aria-label={tr("review.queue.pagination")} className="mt-4 flex flex-wrap gap-2" data-testid="queue-pagination">
              <button
                type="button"
                className={secondaryButton}
                onClick={goFirst}
                disabled={filters.cursor === null}
                data-testid="queue-first"
              >
                {tr("review.queue.first")}
              </button>
              <button
                type="button"
                className={secondaryButton}
                onClick={goPrevious}
                disabled={history.length === 0}
                data-testid="queue-prev"
              >
                {tr("review.queue.previous")}
              </button>
              <button
                type="button"
                className={secondaryButton}
                onClick={() => state.page.next_cursor && goNext(state.page.next_cursor)}
                disabled={!state.page.next_cursor}
                data-testid="queue-next"
              >
                {tr("review.queue.next")}
              </button>
            </nav>
          </>
        ) : null}
      </section>
    </div>
  );
}

function QueueTable({ items }: { items: readonly ReviewQueueItem[] }) {
  return (
    <div className="mt-3 overflow-x-auto">
      <table className="w-full border-collapse" data-testid="queue-table">
        <caption className="sr-only">{tr("review.queue.caption")}</caption>
        <thead>
          <tr>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colCase")}
            </th>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colSla")}
            </th>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colAge")}
            </th>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colMerchant")}
            </th>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colAssignee")}
            </th>
            <th scope="col" className={tableHead}>
              {tr("review.queue.colFlags")}
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr
              key={item.review_item_id}
              data-testid="queue-row"
              data-case-id={item.case_id}
              data-review-item-id={item.review_item_id}
              data-kind={item.kind}
              data-sla-state={item.sla_state}
              data-assigned-to-me={item.assigned_to_me ? "true" : "false"}
            >
              <th scope="row" className={`${tableCell} font-normal`}>
                <Link
                  href={`/review/cases/${encodeURIComponent(item.case_id)}`}
                  className={linkText}
                  data-testid="queue-row-link"
                >
                  <span className="block">{tr(item.kind === "appeal" ? "review.kind.appeal" : "review.kind.review")}</span>
                  <code translate="no" className="block break-all font-mono text-xs">
                    {item.case_id}
                  </code>
                </Link>
              </th>
              <td className={tableCell}>
                <span className={`${badge} ${badgeTone[slaTone(item.sla_state)]}`} data-testid="queue-row-sla">
                  {tr(`review.sla.${item.sla_state}`)}
                </span>
                <span className="mt-1 block text-xs text-stone-700">
                  {tr("review.queue.due", { when: formatTimestamp(item.due_at) })}
                </span>
              </td>
              <td className={tableCell} data-testid="queue-row-age" data-age-seconds={item.age_seconds}>
                {formatAge(item.age_seconds)}
              </td>
              <td className={tableCell}>
                <span className="block">{tDynamic(`industry.${item.industry_id}`, "industry._unknown")}</span>
                <span className="block text-xs text-stone-700">
                  {item.country} · {tDynamic(`segment.${item.segment}`, "industry._unknown")}
                </span>
              </td>
              <td className={tableCell} data-testid="queue-row-assignee">
                {item.assigned_to_me ? (
                  <span className={`${badge} ${badgeTone.info}`}>{tr("review.queue.assignedToMe")}</span>
                ) : item.assignee ? (
                  <code translate="no" className="break-all font-mono text-xs">
                    {item.assignee}
                  </code>
                ) : (
                  <span className="text-stone-700">{tr("review.queue.unassigned")}</span>
                )}
              </td>
              <td className={tableCell}>
                <div className="flex flex-wrap gap-1">
                  {item.has_injection_signal ? (
                    <span className={`${badge} ${badgeTone.warn}`} data-testid="queue-row-injection">
                      {tr("review.queue.injectionChip")}
                    </span>
                  ) : null}
                  {item.reason_codes.slice(0, 3).map((code) => (
                    <span key={code} className={`${badge} ${badgeTone.neutral}`} title={code}>
                      {humanizeCode(code)}
                    </span>
                  ))}
                  {item.reason_codes.length > 3 ? (
                    <span className="text-xs text-stone-700">
                      {tr("review.queue.moreReasons", { count: item.reason_codes.length - 3 })}
                    </span>
                  ) : null}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
