import { describe, expect, it } from "vitest";
import type { AppealView, CaseStreamEvent, CaseView } from "@/api/types";
import { APPEAL_ID, merchantAppeal } from "@/testing/reviewFixtures";
import {
  advanceStatus,
  caseReducer,
  initialCaseState,
  mergeAppeal,
  parseStreamEvent,
  type CaseAction,
  type CaseState,
} from "./caseReducer";

const CASE_ID = "case_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b";
const AT = "2026-11-30T10:00:00Z";

let seq = 100;
function ev<T extends CaseStreamEvent["type"]>(
  type: T,
  data: Extract<CaseStreamEvent, { type: T }>["data"],
): CaseStreamEvent {
  seq += 1;
  return { id: String(seq), type, case_id: CASE_ID, occurred_at: AT, data } as CaseStreamEvent;
}

const run = (actions: CaseAction[], start: CaseState = { ...initialCaseState, caseId: CASE_ID }): CaseState =>
  actions.reduce(caseReducer, start);

function view(overrides: Partial<CaseView> = {}): CaseView {
  return {
    id: CASE_ID,
    status: "declined",
    created_at: AT,
    updated_at: AT,
    claimed: true,
    profile: null,
    profile_revision: 1,
    required_checks: [],
    checks: [],
    last_event_cursor: "1",
    ...overrides,
  };
}

const declined = ev("case.decided", { tier: "DECLINE", template_id: "decision.declined_legal", message: "Declined." });

describe("caseReducer: appeals (J9)", () => {
  it("hydrates the appeal from the snapshot", () => {
    const state = run([{ type: "hydrated", view: view({ appeal: merchantAppeal() }) }]);
    expect(state.appeal?.status).toBe("open");
    expect(state.status).toBe("declined");
  });

  it("appeal.opened asks for a snapshot refresh (the event carries ids only)", () => {
    const before = run([{ type: "event", event: declined }]);
    const after = run([{ type: "event", event: ev("appeal.opened", { appeal_id: APPEAL_ID, due_at: AT }) }], before);
    expect(after.refreshRequests).toBe(before.refreshRequests + 1);
    expect(after.appeal).toBeNull();
  });

  it("appeal.statement_received updates the count and template copy, never decreasing", () => {
    const start = run([{ type: "hydrated", view: view({ appeal: merchantAppeal({ statements_submitted: 2 }) }) }]);
    const received = run(
      [
        {
          type: "event",
          event: ev("appeal.statement_received", {
            appeal_id: APPEAL_ID,
            statements_submitted: 3,
            template_id: "appeal.received",
            message: "We received your details.",
          }),
        },
      ],
      start,
    );
    expect(received.appeal).toMatchObject({
      statements_submitted: 3,
      can_submit: false,
      template_id: "appeal.received",
      message: "We received your details.",
    });
    const stale = run(
      [
        {
          type: "event",
          event: ev("appeal.statement_received", {
            appeal_id: APPEAL_ID,
            statements_submitted: 1,
            template_id: "appeal.received",
            message: "old",
          }),
        },
      ],
      received,
    );
    expect(stale.appeal?.statements_submitted).toBe(3);
  });

  it("appeal.decided (upheld) closes the appeal and keeps the case declined", () => {
    const start = run([
      { type: "event", event: declined },
      { type: "hydrated", view: view({ appeal: merchantAppeal() }) },
    ]);
    const decided = run(
      [
        {
          type: "event",
          event: ev("appeal.decided", {
            appeal_id: APPEAL_ID,
            outcome: "upheld",
            template_id: "appeal.upheld",
            message: "Upheld.",
          }),
        },
      ],
      start,
    );
    expect(decided.appeal).toMatchObject({ status: "decided", outcome: "upheld", can_submit: false, decided_at: AT });
    expect(decided.status).toBe("declined");
    expect(decided.refreshRequests).toBeGreaterThan(start.refreshRequests);
  });

  it("an overturned appeal lets a declined case move on to payment, and nothing moves it back", () => {
    const overturned = run([
      { type: "event", event: declined },
      { type: "hydrated", view: view({ appeal: merchantAppeal() }) },
      {
        type: "event",
        event: ev("appeal.decided", {
          appeal_id: APPEAL_ID,
          outcome: "overturned",
          template_id: "appeal.overturned",
          message: "Overturned.",
        }),
      },
      { type: "event", event: ev("case.decided", { tier: "T2_CONDITIONAL", template_id: "decision.t2", message: "Approved." }) },
      {
        type: "event",
        event: ev("payment.link_created", {
          approve_url: "https://mock.test/approve/1",
          amount: { amount_minor: 100, currency: "USD" },
        }),
      },
    ]);
    expect(overturned.status).toBe("awaiting_payment");
    expect(overturned.decision?.tier).toBe("T2_CONDITIONAL");

    // Replaying the original decline, or an older declined snapshot, doesn't regress.
    const replayed = run(
      [
        { type: "event", event: { ...declined, id: "999" } },
        { type: "hydrated", view: view({ status: "declined", appeal: merchantAppeal() }) },
      ],
      overturned,
    );
    expect(replayed.status).toBe("awaiting_payment");
    expect(replayed.appeal?.status).toBe("decided");
  });

  it("a fresh page load converges from an overturned snapshot plus a full replay", () => {
    const snapshot = view({
      status: "awaiting_payment",
      appeal: merchantAppeal({ status: "decided", outcome: "overturned", can_submit: false }),
    });
    const state = run([
      { type: "hydrated", view: snapshot },
      { type: "event", event: { ...declined, id: "1" } },
    ]);
    expect(state.status).toBe("awaiting_payment");
  });

  it("without an overturned appeal, declined stays terminal", () => {
    expect(advanceStatus("declined", "awaiting_payment")).toBe("declined");
    expect(advanceStatus("declined", "awaiting_payment", true)).toBe("awaiting_payment");
    expect(advanceStatus("awaiting_payment", "declined", true)).toBe("awaiting_payment");
  });

  it("claiming with an open appeal re-reads the snapshot (can_submit depends on the claim)", () => {
    const withAppeal = run([{ type: "hydrated", view: view({ claimed: false, appeal: merchantAppeal({ can_submit: false }) }) }]);
    const claimed = run([{ type: "claimed" }], withAppeal);
    expect(claimed.claimed).toBe(true);
    expect(claimed.refreshRequests).toBe(withAppeal.refreshRequests + 1);
    const noAppeal = run([{ type: "claimed" }]);
    expect(noAppeal.refreshRequests).toBe(0);
  });

  it("appealSubmitted stores the returned view (counts and copy only, never the statement)", () => {
    const start = run([{ type: "hydrated", view: view({ appeal: merchantAppeal() }) }]);
    const next = run(
      [{ type: "appealSubmitted", appeal: merchantAppeal({ statements_submitted: 1, template_id: "appeal.received" }) }],
      start,
    );
    expect(next.appeal?.statements_submitted).toBe(1);
    expect(JSON.stringify(next)).not.toContain("statement\":");
  });
});

describe("mergeAppeal", () => {
  const open: AppealView = merchantAppeal({ statements_submitted: 2 });
  it("keeps a decided appeal decided and the higher statement count", () => {
    const decided = merchantAppeal({ status: "decided", outcome: "upheld", can_submit: false });
    expect(mergeAppeal(decided, open)).toBe(decided);
    expect(mergeAppeal(open, merchantAppeal({ statements_submitted: 1 }))?.statements_submitted).toBe(2);
    expect(mergeAppeal(open, null)).toBe(open);
    expect(mergeAppeal(null, open)).toBe(open);
  });
  it("disables submit at the cap even if the server copy is stale", () => {
    expect(mergeAppeal(merchantAppeal({ statements_submitted: 3 }), merchantAppeal({ statements_submitted: 2 }))?.can_submit).toBe(
      false,
    );
  });
});

describe("parseStreamEvent: M2 appeal events", () => {
  it("accepts appeal.opened, appeal.statement_received and appeal.decided", () => {
    for (const [type, data] of [
      ["appeal.opened", { appeal_id: APPEAL_ID, due_at: AT }],
      ["appeal.statement_received", { appeal_id: APPEAL_ID, statements_submitted: 1, template_id: "a", message: "m" }],
      ["appeal.decided", { appeal_id: APPEAL_ID, outcome: "upheld", template_id: "a", message: "m" }],
    ] as const) {
      const raw = JSON.stringify({ id: "7", type, case_id: CASE_ID, occurred_at: AT, data });
      expect(parseStreamEvent(type, raw)?.type).toBe(type);
    }
  });
});
