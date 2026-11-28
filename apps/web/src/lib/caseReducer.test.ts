import { describe, expect, it } from "vitest";
import type { CaseStreamEvent, CaseView } from "@/api/types";
import {
  advanceStatus,
  caseReducer,
  initialCaseState,
  parseStreamEvent,
  type CaseAction,
  type CaseState,
} from "./caseReducer";

const CASE_ID = "case_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b";
const MSG_1 = "msg_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a51";
const AT = "2026-11-27T10:00:00Z";

let seq = 0;
function ev<T extends CaseStreamEvent["type"]>(
  type: T,
  data: Extract<CaseStreamEvent, { type: T }>["data"],
  id?: string,
): CaseStreamEvent {
  seq += 1;
  return { id: id ?? String(seq), type, case_id: CASE_ID, occurred_at: AT, data } as CaseStreamEvent;
}

function run(actions: CaseAction[], start: CaseState = { ...initialCaseState, caseId: CASE_ID }): CaseState {
  return actions.reduce(caseReducer, start);
}

function view(overrides: Partial<CaseView> = {}): CaseView {
  return {
    id: CASE_ID,
    status: "intake",
    created_at: AT,
    updated_at: AT,
    claimed: false,
    profile: null,
    profile_revision: 0,
    required_checks: [],
    checks: [],
    last_event_cursor: "1",
    ...overrides,
  };
}

const J1_EVENTS: CaseStreamEvent[] = [
  ev("case.created", {}, "1"),
  ev("agent.message", { message_id: MSG_1, text: "Thanks! Here's what I understood." }, "2"),
  ev("profile.drafted", { profile_revision: 1 }, "3"),
  ev(
    "profile.confirmed",
    {
      profile_revision: 1,
      bundle_version: "1.0.0+abcdef012345",
      required_checks: ["identity", "sanctions", "web_presence", "tax_id"],
    },
    "4",
  ),
  ev("check.started", { check: "identity" }, "5"),
  ev("check.action_required", { check: "identity", action_url: "https://mock.test/inquiry/1" }, "6"),
  ev("check.completed", { check: "identity", status: "pass" }, "7"),
  ev("check.completed", { check: "sanctions", status: "pass" }, "8"),
  ev("check.completed", { check: "web_presence", status: "pass" }, "9"),
  ev("check.completed", { check: "tax_id", status: "pass" }, "10"),
  ev("case.decided", { tier: "T1_AUTO_APPROVE", template_id: "approved_t1", message: "You're approved." }, "11"),
  ev("integration.recommended", { primary_integration_id: "payment_links" }, "12"),
  ev(
    "payment.link_created",
    { approve_url: "https://mock.test/approve/1", amount: { amount_minor: 100, currency: "USD" } },
    "13",
  ),
  ev("payment.completed", { amount: { amount_minor: 100, currency: "USD" } }, "14"),
  ev("case.live", { ttft_seconds: 212.5 }, "15"),
];

describe("caseReducer: J1 happy path", () => {
  it("walks intake -> draft -> confirm -> checks -> T1 -> payment -> live", () => {
    const state = run(J1_EVENTS.map((event) => ({ type: "event", event })));
    expect(state.status).toBe("live");
    expect(state.messages).toEqual([{ id: MSG_1, role: "agent", text: "Thanks! Here's what I understood." }]);
    expect(state.profileRevision).toBe(1);
    expect(state.requiredChecks).toEqual(["identity", "sanctions", "web_presence", "tax_id"]);
    expect(Object.values(state.checks).map((c) => c.status)).toEqual(["pass", "pass", "pass", "pass"]);
    expect(state.decision?.tier).toBe("T1_AUTO_APPROVE");
    expect(state.payment?.status).toBe("completed");
    expect(state.payment?.approve_url).toBe("https://mock.test/approve/1");
    expect(state.ttftSeconds).toBe(212.5);
    expect(state.liveAt).toBe(AT);
    expect(state.lastEventId).toBe("15");
  });

  it("requests a snapshot refresh for draft, decision, integration and resync events", () => {
    const state = run(J1_EVENTS.map((event) => ({ type: "event", event })));
    expect(state.refreshRequests).toBe(3); // profile.drafted, case.decided, integration.recommended
    const resynced = caseReducer(state, { type: "event", event: ev("stream.resync", { reason: "cursor_expired" }) });
    expect(resynced.refreshRequests).toBe(4);
  });

  it("seeds pending checks on confirmation and records action URLs", () => {
    const state = run(J1_EVENTS.slice(0, 6).map((event) => ({ type: "event", event })));
    expect(state.status).toBe("verifying");
    expect(state.checks["identity"]).toEqual({
      check: "identity",
      status: "action_required",
      action_url: "https://mock.test/inquiry/1",
    });
    expect(state.checks["tax_id"]?.status).toBe("pending");
  });
});

describe("caseReducer: idempotency and ordering", () => {
  it("ignores an event id it has already applied", () => {
    const once = run([{ type: "event", event: J1_EVENTS[1]! }]);
    const twice = caseReducer(once, { type: "event", event: J1_EVENTS[1]! });
    expect(twice).toBe(once);
  });

  it("does not duplicate an agent message re-sent under a new event id", () => {
    const state = run([
      { type: "event", event: ev("agent.message", { message_id: MSG_1, text: "hi" }, "a") },
      { type: "event", event: ev("agent.message", { message_id: MSG_1, text: "hi" }, "b") },
    ]);
    expect(state.messages).toHaveLength(1);
  });

  it("replaying the full stream over a newer snapshot never moves state backwards", () => {
    const snapshot = view({
      status: "live",
      profile_revision: 1,
      profile_confirmed_at: AT,
      required_checks: ["identity"],
      checks: [{ check: "identity", status: "pass", completed_at: AT }],
      payment: { status: "completed", amount: { amount_minor: 100, currency: "USD" }, sandbox: true },
      ttft_seconds: 200,
    });
    let state = run([{ type: "hydrated", view: snapshot }]);
    const statuses: (string | null)[] = [];
    for (const event of J1_EVENTS) {
      state = caseReducer(state, { type: "event", event });
      statuses.push(state.status);
    }
    expect(new Set(statuses)).toEqual(new Set(["live"]));
    expect(state.checks["identity"]?.status).toBe("pass");
    expect(state.payment?.status).toBe("completed");
    expect(state.messages).toHaveLength(1);
  });

  it("an in-flight check event never overrides a terminal result", () => {
    const state = run([
      { type: "event", event: ev("check.completed", { check: "sanctions", status: "pass" }) },
      { type: "event", event: ev("check.started", { check: "sanctions" }) },
      { type: "event", event: ev("check.action_required", { check: "sanctions", action_url: "https://x.test/" }) },
    ]);
    expect(state.checks["sanctions"]?.status).toBe("pass");
  });

  it("a stale snapshot does not regress status or checks", () => {
    const state = run([
      { type: "event", event: J1_EVENTS[3]! },
      { type: "event", event: ev("check.completed", { check: "identity", status: "pass" }) },
      { type: "hydrated", view: view({ status: "awaiting_confirmation", checks: [{ check: "identity", status: "pending" }] }) },
    ]);
    expect(state.status).toBe("verifying");
    expect(state.checks["identity"]?.status).toBe("pass");
  });
});

describe("caseReducer: decisions and terminal states", () => {
  it("T3 moves to in_review and DECLINE to declined", () => {
    const review = run([
      { type: "event", event: ev("case.decided", { tier: "T3_REVIEW", template_id: "review", message: "m" }) },
    ]);
    expect(review.status).toBe("in_review");
    const declined = run([
      { type: "event", event: ev("case.decided", { tier: "DECLINE", template_id: "legal", message: "m" }) },
    ]);
    expect(declined.status).toBe("declined");
  });

  it("T2 keeps verifying until the payment link exists", () => {
    const state = run([
      { type: "event", event: J1_EVENTS[3]! },
      {
        type: "event",
        event: ev("case.decided", {
          tier: "T2_CONDITIONAL",
          template_id: "t2",
          message: "m",
          monthly_limit: { amount_minor: 500000, currency: "USD" },
        }),
      },
    ]);
    expect(state.status).toBe("verifying");
    expect(state.decision?.monthlyLimit).toEqual({ amount_minor: 500000, currency: "USD" });
  });

  it("waitlists with the template message", () => {
    const state = run([
      { type: "event", event: ev("case.waitlisted", { template_id: "waitlist", message: "Not yet supported." }) },
    ]);
    expect(state.status).toBe("waitlisted");
    expect(state.waitlistMessage).toBe("Not yet supported.");
  });

  it("hydrates decision conditions, integration and claim from the snapshot", () => {
    const state = run([
      {
        type: "hydrated",
        view: view({
          status: "awaiting_payment",
          claimed: true,
          decision: {
            tier: "T2_CONDITIONAL",
            template_id: "t2",
            message: "Approved with conditions.",
            conditions: [{ code: "rolling_reserve", text: "A 5% reserve applies." }],
            decided_at: AT,
            bundle_version: "1.0.0+abcdef012345",
          },
          integration: {
            primary: { id: "payment_links", name: "Payment links", effort: "None", time_to_live: "Minutes", description: "d" },
            alternatives: [],
          },
        }),
      },
    ]);
    expect(state.claimed).toBe(true);
    expect(state.decision?.conditions).toHaveLength(1);
    expect(state.integration?.primary.id).toBe("payment_links");
  });
});

describe("caseReducer: optimistic merchant messages", () => {
  it("queues, marks sent (awaiting agent) and clears waiting on the agent reply", () => {
    let state = run([{ type: "merchantMessageQueued", localId: "local:1", text: "I make candles", idempotencyKey: "k1" }]);
    expect(state.messages[0]).toMatchObject({ role: "merchant", delivery: "sending", idempotencyKey: "k1" });
    state = caseReducer(state, { type: "merchantMessageSent", localId: "local:1" });
    expect(state.messages[0]?.delivery).toBe("sent");
    expect(state.awaitingAgent).toBe(true);
    state = caseReducer(state, { type: "event", event: ev("agent.message", { message_id: MSG_1, text: "ok" }) });
    expect(state.awaitingAgent).toBe(false);
    expect(state.messages.map((m) => m.role)).toEqual(["merchant", "agent"]);
  });

  it("marks failures and retries without losing the idempotency key", () => {
    let state = run([
      { type: "merchantMessageQueued", localId: "local:1", text: "x", idempotencyKey: "k1" },
      { type: "merchantMessageFailed", localId: "local:1" },
    ]);
    expect(state.messages[0]?.delivery).toBe("failed");
    state = caseReducer(state, { type: "merchantMessageRetrying", localId: "local:1" });
    expect(state.messages[0]).toMatchObject({ delivery: "sending", idempotencyKey: "k1" });
  });

  it("confirmAccepted moves to verifying; claimed is sticky; reset clears state", () => {
    let state = run([
      { type: "hydrated", view: view({ status: "awaiting_confirmation", profile_revision: 2 }) },
      { type: "confirmAccepted", profileRevision: 3 },
      { type: "claimed" },
    ]);
    expect(state.status).toBe("verifying");
    expect(state.profileRevision).toBe(3);
    expect(state.claimed).toBe(true);
    state = caseReducer(state, { type: "hydrated", view: view({ status: "verifying", claimed: false }) });
    expect(state.claimed).toBe(true);
    expect(caseReducer(state, { type: "reset", caseId: "case_other" })).toEqual({
      ...initialCaseState,
      caseId: "case_other",
    });
  });
});

describe("advanceStatus", () => {
  it("only moves forward, allowing equal-rank switches", () => {
    expect(advanceStatus(null, "verifying")).toBe("verifying");
    expect(advanceStatus("verifying", "awaiting_confirmation")).toBe("verifying");
    expect(advanceStatus("in_review", "awaiting_payment")).toBe("awaiting_payment");
    expect(advanceStatus("live", "intake")).toBe("live");
  });
});

describe("parseStreamEvent", () => {
  const valid = JSON.stringify({
    id: "3",
    type: "profile.drafted",
    case_id: CASE_ID,
    occurred_at: AT,
    data: { profile_revision: 1 },
  });

  it("accepts a well-formed event whose SSE name matches its type", () => {
    expect(parseStreamEvent("profile.drafted", valid)?.type).toBe("profile.drafted");
    expect(parseStreamEvent("message", valid)?.type).toBe("profile.drafted");
  });

  it("rejects invalid JSON, missing fields, mismatched names and unknown types", () => {
    expect(parseStreamEvent("profile.drafted", "{not json")).toBeNull();
    expect(parseStreamEvent("profile.drafted", "null")).toBeNull();
    expect(parseStreamEvent("profile.drafted", JSON.stringify({ id: "1", type: "profile.drafted" }))).toBeNull();
    expect(parseStreamEvent("case.live", valid)).toBeNull();
    const unknown = JSON.stringify({ id: "1", type: "x.y", case_id: CASE_ID, occurred_at: AT, data: {} });
    expect(parseStreamEvent("x.y", unknown)).toBeNull();
  });
});
