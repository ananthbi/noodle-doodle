/**
 * Pure state machine for the J1 merchant view. Inputs are the `GET /v1/cases/{id}` snapshot (authoritative for
 * fields that events don't carry) and `CaseStreamEvent`s (replayed from the start of the stream on every page
 * load, then live). Both paths converge: the reducer is idempotent per event id and never moves the case or a
 * check backwards, so replaying old events over a newer snapshot is harmless.
 *
 * Only ids, statuses, template-rendered copy and the merchant's own chat turns live here. Sensitive inputs
 * (email, identity data) never enter this state.
 */
import type {
  AppealView,
  CaseStatus,
  CaseStreamEvent,
  CaseView,
  CheckStatus,
  CheckView,
  DecisionView,
  IntegrationRecommendation,
  MerchantProfileView,
  Money,
  PaymentView,
  Tier,
} from "@/api/types";

export type MessageDelivery = "sending" | "sent" | "failed";

export interface ChatMessage {
  /** `msg_...` for server-known messages, `local:<uuid>` for optimistic merchant turns. */
  readonly id: string;
  readonly role: "agent" | "merchant";
  readonly text: string;
  readonly delivery?: MessageDelivery;
  /** Kept so a retry reuses the same key (the server de-duplicates). */
  readonly idempotencyKey?: string;
}

export interface DecisionState {
  readonly tier: Tier;
  readonly templateId: string;
  readonly message: string;
  readonly monthlyLimit: Money | null;
  readonly conditions: DecisionView["conditions"];
}

export interface CaseState {
  readonly caseId: string | null;
  readonly status: CaseStatus | null;
  readonly profile: MerchantProfileView | null;
  readonly profileRevision: number;
  readonly profileConfirmedAt: string | null;
  readonly claimed: boolean;
  readonly requiredChecks: readonly string[];
  readonly checks: Readonly<Record<string, CheckView>>;
  readonly decision: DecisionState | null;
  readonly integration: IntegrationRecommendation | null;
  readonly payment: PaymentView | null;
  readonly liveAt: string | null;
  readonly ttftSeconds: number | null;
  readonly waitlistMessage: string | null;
  /** Appeal of an automated decline (M2). Template copy and counters only; never the statement text. */
  readonly appeal: AppealView | null;
  readonly messages: readonly ChatMessage[];
  readonly seenEventIds: Readonly<Record<string, true>>;
  readonly lastEventId: string | undefined;
  /** Incremented whenever the snapshot must be re-read (draft ready, integration ranked, resync...). */
  readonly refreshRequests: number;
  readonly awaitingAgent: boolean;
}

export type CaseAction =
  | { type: "reset"; caseId: string }
  | { type: "hydrated"; view: CaseView }
  | { type: "event"; event: CaseStreamEvent }
  | { type: "merchantMessageQueued"; localId: string; text: string; idempotencyKey: string }
  | { type: "merchantMessageSent"; localId: string }
  | { type: "merchantMessageFailed"; localId: string }
  | { type: "merchantMessageRetrying"; localId: string }
  | { type: "confirmAccepted"; profileRevision: number }
  | { type: "claimed" }
  | { type: "appealSubmitted"; appeal: AppealView };

export const initialCaseState: CaseState = {
  caseId: null,
  status: null,
  profile: null,
  profileRevision: 0,
  profileConfirmedAt: null,
  claimed: false,
  requiredChecks: [],
  checks: {},
  decision: null,
  integration: null,
  payment: null,
  liveAt: null,
  ttftSeconds: null,
  waitlistMessage: null,
  appeal: null,
  messages: [],
  seenEventIds: {},
  lastEventId: undefined,
  refreshRequests: 0,
  awaitingAgent: false,
};

const STATUS_RANK: Record<CaseStatus, number> = {
  intake: 0,
  awaiting_confirmation: 1,
  verifying: 2,
  in_review: 3,
  awaiting_payment: 3,
  live: 5,
  declined: 5,
  waitlisted: 5,
};

/**
 * Case status only moves forward (equal rank may switch, e.g. review -> payment after a human approval).
 * The one sanctioned way back from `declined` is an overturned appeal (ADR-0001 D6): once the appeal is known to be
 * overturned, `declined` ranks below the payment states, so neither replayed events nor an older snapshot can put
 * the case back to declined.
 */
export function advanceStatus(current: CaseStatus | null, next: CaseStatus, appealOverturned = false): CaseStatus {
  if (current === null) return next;
  const rank = (status: CaseStatus): number =>
    appealOverturned && status === "declined" ? STATUS_RANK.verifying : STATUS_RANK[status];
  return rank(next) >= rank(current) ? next : current;
}

function isOverturned(appeal: AppealView | null): boolean {
  return appeal?.status === "decided" && appeal.outcome === "overturned";
}

/** Appeals are monotonic too: a decided appeal never reopens and the statement count never drops. */
export function mergeAppeal(existing: AppealView | null, next: AppealView | null | undefined): AppealView | null {
  if (!next) return existing;
  if (!existing || existing.id !== next.id) return next;
  if (existing.status === "decided" && next.status !== "decided") return existing;
  const statements = Math.max(existing.statements_submitted, next.statements_submitted);
  return {
    ...next,
    statements_submitted: statements,
    can_submit: next.can_submit && statements < next.max_statements,
  };
}

const IN_FLIGHT: ReadonlySet<CheckStatus> = new Set<CheckStatus>(["pending", "action_required"]);

export function isTerminalCheckStatus(status: CheckStatus): boolean {
  return !IN_FLIGHT.has(status);
}

/** A check never goes from a terminal result back to an in-flight state. */
function mergeCheck(existing: CheckView | undefined, next: CheckView): CheckView {
  if (existing && isTerminalCheckStatus(existing.status) && !isTerminalCheckStatus(next.status)) {
    return existing;
  }
  return next;
}

function mergePayment(existing: PaymentView | null, next: PaymentView | null): PaymentView | null {
  if (next === null) return existing;
  if (existing?.status === "completed" && next.status !== "completed") return existing;
  return next;
}

function decisionFromView(view: DecisionView): DecisionState {
  return {
    tier: view.tier,
    templateId: view.template_id,
    message: view.message,
    monthlyLimit: view.monthly_limit ?? null,
    conditions: view.conditions,
  };
}

function statusForTier(tier: Tier): CaseStatus | null {
  switch (tier) {
    case "T3_REVIEW":
      return "in_review";
    case "DECLINE":
      return "declined";
    default:
      return null; // T1/T2 move to awaiting_payment when the payment link is created.
  }
}

function hydrate(state: CaseState, view: CaseView): CaseState {
  const checks: Record<string, CheckView> = { ...state.checks };
  for (const check of view.checks) {
    checks[check.check] = mergeCheck(checks[check.check], check);
  }
  const appeal = mergeAppeal(state.appeal, view.appeal);
  return {
    ...state,
    caseId: view.id,
    appeal,
    status: advanceStatus(state.status, view.status, isOverturned(appeal)),
    profile: view.profile ?? state.profile,
    profileRevision: Math.max(state.profileRevision, view.profile_revision),
    profileConfirmedAt: view.profile_confirmed_at ?? state.profileConfirmedAt,
    claimed: state.claimed || view.claimed,
    requiredChecks: view.required_checks.length > 0 ? view.required_checks : state.requiredChecks,
    checks,
    decision: view.decision ? decisionFromView(view.decision) : state.decision,
    integration: view.integration ?? state.integration,
    payment: mergePayment(state.payment, view.payment ?? null),
    liveAt: view.live_at ?? state.liveAt,
    ttftSeconds: view.ttft_seconds ?? state.ttftSeconds,
  };
}

function requestRefresh(state: CaseState): CaseState {
  return { ...state, refreshRequests: state.refreshRequests + 1 };
}

function applyEvent(state: CaseState, event: CaseStreamEvent): CaseState {
  const next: CaseState = {
    ...state,
    seenEventIds: { ...state.seenEventIds, [event.id]: true },
    lastEventId: event.id,
  };

  switch (event.type) {
    case "case.created":
      return { ...next, status: advanceStatus(next.status, "intake") };

    case "agent.message": {
      if (next.messages.some((m) => m.id === event.data.message_id)) {
        return { ...next, awaitingAgent: false };
      }
      const message: ChatMessage = { id: event.data.message_id, role: "agent", text: event.data.text };
      return { ...next, messages: [...next.messages, message], awaitingAgent: false };
    }

    case "profile.drafted":
      return requestRefresh({
        ...next,
        status: advanceStatus(next.status, "awaiting_confirmation"),
        profileRevision: Math.max(next.profileRevision, event.data.profile_revision),
        awaitingAgent: false,
      });

    case "profile.confirmed": {
      const checks: Record<string, CheckView> = { ...next.checks };
      for (const name of event.data.required_checks) {
        checks[name] ??= { check: name, status: "pending" };
      }
      return {
        ...next,
        status: advanceStatus(next.status, "verifying"),
        profileRevision: Math.max(next.profileRevision, event.data.profile_revision),
        profileConfirmedAt: next.profileConfirmedAt ?? event.occurred_at,
        requiredChecks: event.data.required_checks,
        checks,
      };
    }

    case "check.started":
      return {
        ...next,
        checks: {
          ...next.checks,
          [event.data.check]: mergeCheck(next.checks[event.data.check], {
            check: event.data.check,
            status: "pending",
          }),
        },
      };

    case "check.action_required":
      return {
        ...next,
        checks: {
          ...next.checks,
          [event.data.check]: mergeCheck(next.checks[event.data.check], {
            check: event.data.check,
            status: "action_required",
            action_url: event.data.action_url,
          }),
        },
      };

    case "check.completed":
      return {
        ...next,
        checks: {
          ...next.checks,
          [event.data.check]: {
            check: event.data.check,
            status: event.data.status,
            completed_at: event.occurred_at,
          },
        },
      };

    case "case.decided": {
      const tierStatus = statusForTier(event.data.tier);
      return requestRefresh({
        ...next,
        status: tierStatus ? advanceStatus(next.status, tierStatus, isOverturned(next.appeal)) : next.status,
        decision: {
          tier: event.data.tier,
          templateId: event.data.template_id,
          message: event.data.message,
          monthlyLimit: event.data.monthly_limit ?? null,
          conditions: next.decision?.conditions ?? [],
        },
      });
    }

    case "integration.recommended":
      return requestRefresh(next);

    case "payment.link_created":
      return {
        ...next,
        status: advanceStatus(next.status, "awaiting_payment", isOverturned(next.appeal)),
        payment: mergePayment(next.payment, {
          status: "link_created",
          approve_url: event.data.approve_url,
          amount: event.data.amount,
          sandbox: next.payment?.sandbox ?? true,
          completed_at: null,
        }),
      };

    case "payment.completed":
      return {
        ...next,
        payment: {
          status: "completed",
          approve_url: next.payment?.approve_url ?? null,
          amount: event.data.amount,
          sandbox: next.payment?.sandbox ?? true,
          completed_at: event.occurred_at,
        },
      };

    case "case.live":
      return {
        ...next,
        status: advanceStatus(next.status, "live", isOverturned(next.appeal)),
        liveAt: next.liveAt ?? event.occurred_at,
        ttftSeconds: event.data.ttft_seconds,
      };

    case "case.waitlisted":
      return {
        ...next,
        status: advanceStatus(next.status, "waitlisted"),
        waitlistMessage: event.data.message,
      };

    case "appeal.opened":
      // The event carries ids only; the snapshot has the template copy and limits.
      return requestRefresh(next);

    case "appeal.statement_received": {
      const appeal = next.appeal;
      if (!appeal || appeal.id !== event.data.appeal_id) return requestRefresh(next);
      if (appeal.status === "decided") return next;
      const statements = Math.max(appeal.statements_submitted, event.data.statements_submitted);
      return {
        ...next,
        appeal: {
          ...appeal,
          statements_submitted: statements,
          can_submit: appeal.can_submit && statements < appeal.max_statements,
          template_id: event.data.template_id,
          message: event.data.message,
        },
      };
    }

    case "appeal.decided": {
      const appeal = next.appeal;
      if (!appeal || appeal.id !== event.data.appeal_id) return requestRefresh(next);
      return requestRefresh({
        ...next,
        appeal: {
          ...appeal,
          status: "decided",
          outcome: event.data.outcome,
          can_submit: false,
          decided_at: appeal.decided_at ?? event.occurred_at,
          template_id: event.data.template_id,
          message: event.data.message,
        },
      });
    }

    case "stream.resync":
      return requestRefresh(next);

    default:
      return next;
  }
}

export function caseReducer(state: CaseState, action: CaseAction): CaseState {
  switch (action.type) {
    case "reset":
      return { ...initialCaseState, caseId: action.caseId };

    case "hydrated":
      return hydrate(state, action.view);

    case "event":
      if (state.seenEventIds[action.event.id]) return state;
      return applyEvent(state, action.event);

    case "merchantMessageQueued":
      return {
        ...state,
        messages: [
          ...state.messages,
          {
            id: action.localId,
            role: "merchant",
            text: action.text,
            delivery: "sending",
            idempotencyKey: action.idempotencyKey,
          },
        ],
      };

    case "merchantMessageSent":
      return {
        ...state,
        awaitingAgent: true,
        messages: state.messages.map((m) =>
          m.id === action.localId ? { ...m, delivery: "sent" as const } : m,
        ),
      };

    case "merchantMessageFailed":
      return {
        ...state,
        messages: state.messages.map((m) =>
          m.id === action.localId ? { ...m, delivery: "failed" as const } : m,
        ),
      };

    case "merchantMessageRetrying":
      return {
        ...state,
        messages: state.messages.map((m) =>
          m.id === action.localId ? { ...m, delivery: "sending" as const } : m,
        ),
      };

    case "confirmAccepted":
      return {
        ...state,
        status: advanceStatus(state.status, "verifying"),
        profileRevision: Math.max(state.profileRevision, action.profileRevision),
      };

    case "claimed":
      // An open appeal's `can_submit` depends on the claim; re-read it.
      return state.appeal ? requestRefresh({ ...state, claimed: true }) : { ...state, claimed: true };

    case "appealSubmitted":
      return { ...state, appeal: mergeAppeal(state.appeal, action.appeal) };

    default:
      return state;
  }
}

/** Parse one SSE message into a typed event, rejecting anything that isn't a well-formed case event. */
export function parseStreamEvent(eventName: string, data: string): CaseStreamEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch {
    return null;
  }
  if (parsed === null || typeof parsed !== "object") return null;
  const candidate = parsed as Partial<Record<"id" | "type" | "case_id" | "occurred_at", unknown>> & {
    data?: unknown;
  };
  if (
    typeof candidate.id !== "string" ||
    typeof candidate.type !== "string" ||
    typeof candidate.case_id !== "string" ||
    typeof candidate.occurred_at !== "string" ||
    candidate.data === null ||
    typeof candidate.data !== "object"
  ) {
    return null;
  }
  if (eventName !== "message" && eventName !== candidate.type) return null;
  if (!KNOWN_EVENT_TYPES.has(candidate.type)) return null;
  return parsed as CaseStreamEvent;
}

const KNOWN_EVENT_TYPES: ReadonlySet<string> = new Set<CaseStreamEvent["type"]>([
  "case.created",
  "agent.message",
  "profile.drafted",
  "profile.confirmed",
  "check.started",
  "check.action_required",
  "check.completed",
  "case.decided",
  "integration.recommended",
  "payment.link_created",
  "payment.completed",
  "case.live",
  "case.waitlisted",
  "appeal.opened",
  "appeal.statement_received",
  "appeal.decided",
  "stream.resync",
]);
