/**
 * Pure helpers for the reviewer console: queue filters <-> URL (so filters and the page survive refresh),
 * SLA age formatting, evidence anchors, untrusted-text hardening, decision-form validation and problem-code copy.
 */
import type {
  ApprovalOptions,
  Money,
  ProblemCode,
  ReviewCaseEvidence,
  ReviewKind,
  ReviewQueueQuery,
  SlaState,
} from "@/api/types";
import type { ReviewMessageKey } from "@/i18n/reviewMessages";
import { toMinorUnits } from "./format";

// ------------------------------------------------------------------ queue filters

export type AssigneeFilter = "any" | "me" | "unassigned" | (string & {});

export interface QueueFilters {
  readonly kind: ReviewKind | null;
  readonly industry: string | null;
  readonly country: string | null;
  readonly assignee: AssigneeFilter;
  readonly slaState: SlaState | null;
  readonly minAgeHours: number | null;
  readonly maxAgeHours: number | null;
  readonly sort: "due_at" | "opened_at";
  readonly cursor: string | null;
}

export const DEFAULT_FILTERS: QueueFilters = {
  kind: null,
  industry: null,
  country: null,
  assignee: "any",
  slaState: null,
  minAgeHours: null,
  maxAgeHours: null,
  sort: "due_at",
  cursor: null,
};

export const PAGE_SIZE = 25;

const INDUSTRY_PATTERN = /^[a-z_][a-z0-9_]{1,63}$/;
const COUNTRY_PATTERN = /^[A-Z]{2}$/;
const ASSIGNEE_PATTERN = /^(me|unassigned|any|[A-Za-z0-9|._:-]{1,255})$/;
const CURSOR_MAX = 512;
const KINDS: readonly ReviewKind[] = ["review", "appeal"];
const SLA_STATES: readonly SlaState[] = ["ok", "due_soon", "breached"];

function ageParam(value: string | null): number | null {
  if (value === null || !/^\d{1,4}$/.test(value)) return null;
  const n = Number(value);
  return n >= 0 && n <= 8760 ? n : null;
}

/** Parse filters from the URL; anything invalid falls back to the default rather than reaching the API. */
export function filtersFromSearch(search: URLSearchParams): QueueFilters {
  const kind = search.get("kind");
  const industry = search.get("industry");
  const country = search.get("country")?.toUpperCase() ?? null;
  const assignee = search.get("assignee");
  const sla = search.get("sla_state");
  const cursor = search.get("cursor");
  return {
    kind: KINDS.includes(kind as ReviewKind) ? (kind as ReviewKind) : null,
    industry: industry && INDUSTRY_PATTERN.test(industry) ? industry : null,
    country: country && COUNTRY_PATTERN.test(country) ? country : null,
    assignee: assignee && ASSIGNEE_PATTERN.test(assignee) ? assignee : "any",
    slaState: SLA_STATES.includes(sla as SlaState) ? (sla as SlaState) : null,
    minAgeHours: ageParam(search.get("min_age_hours")),
    maxAgeHours: ageParam(search.get("max_age_hours")),
    sort: search.get("sort") === "opened_at" ? "opened_at" : "due_at",
    cursor: cursor && cursor.length <= CURSOR_MAX ? cursor : null,
  };
}

export function filtersToSearch(filters: QueueFilters): URLSearchParams {
  const out = new URLSearchParams();
  if (filters.kind) out.set("kind", filters.kind);
  if (filters.industry) out.set("industry", filters.industry);
  if (filters.country) out.set("country", filters.country);
  if (filters.assignee !== "any") out.set("assignee", filters.assignee);
  if (filters.slaState) out.set("sla_state", filters.slaState);
  if (filters.minAgeHours !== null) out.set("min_age_hours", String(filters.minAgeHours));
  if (filters.maxAgeHours !== null) out.set("max_age_hours", String(filters.maxAgeHours));
  if (filters.sort !== "due_at") out.set("sort", filters.sort);
  if (filters.cursor) out.set("cursor", filters.cursor);
  return out;
}

export function filtersToQuery(filters: QueueFilters, limit: number = PAGE_SIZE): ReviewQueueQuery {
  const query: ReviewQueueQuery = { limit, sort: filters.sort, assignee: filters.assignee };
  if (filters.kind) query.kind = filters.kind;
  if (filters.industry) query.industry = filters.industry;
  if (filters.country) query.country = filters.country;
  if (filters.slaState) query.sla_state = filters.slaState;
  if (filters.minAgeHours !== null) query.min_age_hours = filters.minAgeHours;
  if (filters.maxAgeHours !== null) query.max_age_hours = filters.maxAgeHours;
  if (filters.cursor) query.cursor = filters.cursor;
  return query;
}

// ------------------------------------------------------------------ formatting

/** SLA age as "45 min", "3 h 12 min" or "2 d 4 h". */
export function formatAge(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const minutes = Math.floor(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ${minutes % 60} min`;
  return `${Math.floor(hours / 24)} d ${hours % 24} h`;
}

export function formatTimestamp(iso: string | null | undefined, locale = "en-US"): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return "";
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }).format(ms) + " UTC";
}

/** "high_risk_mcc" -> "High risk mcc". Codes are machine ids; this is a readability aid next to the raw code. */
export function humanizeCode(code: string): string {
  const spaced = code.replace(/[_.:]+/g, " ").trim();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** DOM id for an evidence item so citations can link to it (`check:sanctions` -> `ev-check-sanctions`). */
export function evidenceAnchorId(ref: string): string {
  return `ev-${ref.replace(/[^A-Za-z0-9_-]/g, "-")}`;
}

/** All evidence refs present in a pack (citations that resolve to none of these are shown as unresolved). */
export function collectEvidenceRefs(pack: ReviewCaseEvidence): ReadonlySet<string> {
  const refs = new Set<string>([pack.profile.evidence_ref, pack.policy.evidence_ref]);
  for (const c of pack.checks) refs.add(c.evidence_ref);
  for (const s of pack.signals) refs.add(s.evidence_ref);
  if (pack.risk) refs.add(pack.risk.evidence_ref);
  for (const d of pack.decisions) refs.add(d.evidence_ref);
  for (const a of pack.audit_trail.entries) refs.add(a.evidence_ref);
  for (const st of pack.appeal?.statements ?? []) refs.add(st.evidence_ref);
  return refs;
}

// ------------------------------------------------------------------ untrusted text

/**
 * Characters that can visually disguise untrusted text (bidi overrides/isolates, zero-width and other invisible
 * format characters). React already renders text inertly; this additionally makes hidden characters visible so an
 * attacker cannot make an excerpt read differently from what it contains.
 */
const HIDDEN_CHARS = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]/g;

export function revealHiddenChars(text: string): string {
  return text.replace(HIDDEN_CHARS, (ch) => `[U+${ch.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}]`);
}

// ------------------------------------------------------------------ item state

/** Whether the pack's work item can still be acted on (assign, decide). */
export function isItemOpen(pack: ReviewCaseEvidence): boolean {
  if (pack.review_item.kind === "appeal") return pack.appeal?.status === "open";
  return pack.case.status === "in_review";
}

// ------------------------------------------------------------------ decision form validation

export interface ApprovalInput {
  readonly reasonCode: string;
  /** Whole currency units as typed; empty = use the pinned maximum. */
  readonly limitMajor: string;
  readonly additionalConditions: readonly string[];
}

export type FormError = { readonly field: string; readonly key: ReviewMessageKey };

export interface ApprovalPayload {
  readonly reason_code: string;
  readonly monthly_limit?: Money;
  readonly additional_condition_codes?: string[];
}

/**
 * Validate an approval (or appeal overturn) against the pinned bounds before sending. The API enforces the same
 * bounds and answers 422 `decision_outside_policy` if they disagree (for example a stale page).
 */
export function validateApproval(
  input: ApprovalInput,
  options: ApprovalOptions,
  reasonCodes: readonly string[],
): { errors: FormError[]; payload: ApprovalPayload | null } {
  const errors: FormError[] = [];
  if (!reasonCodes.includes(input.reasonCode)) errors.push({ field: "reason", key: "review.form.errorReason" });

  let monthlyLimit: Money | undefined;
  const raw = input.limitMajor.trim();
  if (raw !== "") {
    if (!/^\d{1,12}(\.\d{1,2})?$/.test(raw)) {
      errors.push({ field: "limit", key: "review.form.errorLimitFormat" });
    } else {
      const minor = toMinorUnits(Number(raw), options.max_monthly_limit.currency);
      if (minor > options.max_monthly_limit.amount_minor) {
        errors.push({ field: "limit", key: "review.form.errorLimitMax" });
      } else if (minor <= 0) {
        errors.push({ field: "limit", key: "review.form.errorLimitFormat" });
      } else {
        monthlyLimit = { amount_minor: minor, currency: options.max_monthly_limit.currency };
      }
    }
  }

  const allowed = new Set(options.optional_conditions.map((c) => c.code));
  const extra = input.additionalConditions.filter((code) => allowed.has(code));
  if (extra.length !== input.additionalConditions.length) {
    errors.push({ field: "conditions", key: "review.form.errorConditions" });
  }

  if (errors.length > 0) return { errors, payload: null };
  return {
    errors,
    payload: {
      reason_code: input.reasonCode,
      ...(monthlyLimit ? { monthly_limit: monthlyLimit } : {}),
      ...(extra.length > 0 ? { additional_condition_codes: extra } : {}),
    },
  };
}

export const NOTE_MAX = 2000;

export function validateNote(note: string, required: boolean): ReviewMessageKey | null {
  const trimmed = note.trim();
  if (required && trimmed === "") return "review.form.errorNoteRequired";
  if (trimmed.length > NOTE_MAX) return "review.form.errorNoteTooLong";
  return null;
}

// ------------------------------------------------------------------ problem codes

const PROBLEM_KEYS: Partial<Record<ProblemCode | "network_error" | "unknown", ReviewMessageKey>> = {
  unauthenticated: "review.problem.unauthenticated",
  forbidden: "review.problem.forbidden",
  not_found: "review.problem.not_found",
  review_item_not_open: "review.problem.review_item_not_open",
  review_assignment_conflict: "review.problem.review_assignment_conflict",
  decision_outside_policy: "review.problem.decision_outside_policy",
  pinned_bundle_unavailable: "review.problem.pinned_bundle_unavailable",
  four_eyes_conflict: "review.problem.four_eyes_conflict",
  appeal_closed: "review.problem.appeal_closed",
  appeal_not_available: "review.problem.appeal_not_available",
  validation_failed: "review.problem.validation_failed",
  rate_limited: "review.problem.rate_limited",
  dependency_unavailable: "review.problem.dependency_unavailable",
  idempotency_request_in_progress: "review.problem.in_progress",
  network_error: "review.problem.network_error",
};

export function problemMessageKey(code: string): ReviewMessageKey {
  return PROBLEM_KEYS[code as ProblemCode] ?? "review.problem.generic";
}
