import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { merchantAppeal } from "@/testing/reviewFixtures";
import { AppealPanel } from "./AppealPanel";
import { DecisionPanel, StatusNotice } from "./OutcomePanels";

const submit = vi.fn();

describe("AppealPanel (J9)", () => {
  it("asks an unclaimed merchant to save progress before adding details", () => {
    const out = renderToStaticMarkup(<AppealPanel appeal={merchantAppeal({ can_submit: false })} claimed={false} onSubmit={submit} />);
    expect(out).toContain('data-testid="appeal-claim-prompt"');
    expect(out).toContain('data-testid="appeal-claim-button"');
    expect(out).not.toContain('data-testid="appeal-form"');
    expect(out).toContain('data-testid="appeal-due"');
    expect(out).toContain("December 7, 2026");
  });

  it("shows a labelled statement form for a claimed merchant", () => {
    const out = renderToStaticMarkup(<AppealPanel appeal={merchantAppeal({ statements_submitted: 1 })} claimed onSubmit={submit} />);
    expect(out).toContain('data-testid="appeal-form"');
    expect(out).toMatch(/<label for="appeal-statement"/);
    expect(out).toContain('maxLength="4000"');
    expect(out).toContain("You&#x27;ve sent 1 of 3 statements.");
  });

  it("stops offering the form at the statement cap", () => {
    const out = renderToStaticMarkup(<AppealPanel appeal={merchantAppeal({ statements_submitted: 3, can_submit: false })} claimed onSubmit={submit} />);
    expect(out).toContain('data-testid="appeal-limit-reached"');
    expect(out).not.toContain('data-testid="appeal-form"');
  });

  it("shows the template copy and outcome once decided", () => {
    const out = renderToStaticMarkup(
      <AppealPanel
        appeal={merchantAppeal({ status: "decided", outcome: "overturned", can_submit: false, template_id: "appeal.overturned", message: "Good news." })}
        claimed
        onSubmit={submit}
      />,
    );
    expect(out).toContain('data-appeal-status="decided"');
    expect(out).toContain('data-testid="appeal-outcome" data-outcome="overturned"');
    expect(out).toContain("Good news.");
    expect(out).not.toContain('data-testid="appeal-form"');
  });
});

describe("DecisionPanel conditions (J4)", () => {
  it("lists template conditions with plain-language help for reserve and payout hold", () => {
    const out = renderToStaticMarkup(
      <DecisionPanel
        decision={{
          tier: "T2_CONDITIONAL",
          templateId: "decision.t2_conditional",
          message: "Approved with conditions.",
          monthlyLimit: { amount_minor: 1_000_000, currency: "USD" },
          conditions: [
            { code: "rolling_reserve", text: "10% rolling reserve held for 90 days." },
            { code: "payout_hold", text: "Payouts held for 7 days." },
          ],
        }}
      />,
    );
    expect(out).toContain('data-testid="decision-conditions-intro"');
    expect(out).toContain('data-code="rolling_reserve"');
    expect(out).toContain("10% rolling reserve held for 90 days.");
    expect(out.match(/data-testid="decision-condition-help"/g)).toHaveLength(2);
    expect(out).toContain("$10,000.00");
  });

  it("drops the generic review line when the appeal panel covers it", () => {
    const decision = { tier: "DECLINE" as const, templateId: "decision.declined_legal", message: "No.", monthlyLimit: null, conditions: [] };
    expect(renderToStaticMarkup(<DecisionPanel decision={decision} />)).toContain("ask for a person");
    expect(renderToStaticMarkup(<DecisionPanel decision={decision} hasAppeal />)).not.toContain("ask for a person");
  });
});

describe("StatusNotice", () => {
  it("waitlist (J5) shows the template message and what happens next", () => {
    const out = renderToStaticMarkup(<StatusNotice status="waitlisted" waitlistMessage="We don't support GB yet." />);
    expect(out).toContain('data-testid="status-waitlisted"');
    expect(out).toContain("We don&#x27;t support GB yet.");
    expect(out).toContain('data-testid="status-waitlisted-next"');
    expect(out).toContain("Save your progress");
    const claimed = renderToStaticMarkup(<StatusNotice status="waitlisted" waitlistMessage={null} claimed />);
    expect(claimed).toContain("We&#x27;ll email you");
  });

  it("in review says nothing is needed from the merchant", () => {
    const out = renderToStaticMarkup(<StatusNotice status="in_review" waitlistMessage={null} />);
    expect(out).toContain('data-testid="status-in_review-next"');
    expect(out).toContain("You don&#x27;t need to do anything");
  });
});
